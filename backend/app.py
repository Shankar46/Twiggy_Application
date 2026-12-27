"""Auth and profile (M1) and the eval token contract."""
import asyncio
import contextlib
import hashlib
import hmac
import json
import os
import secrets
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from sqlalchemy import JSON, ForeignKey, create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column
from sqlalchemy.pool import StaticPool

from backend import genie, mcp_server, shop
from backend.catalogue import Refused, load, search, violations
from backend.confirmation import ConfirmationError, DbConfirmationGate
from backend.lifecycle import STATUSES
from backend.shop import Base, ChatState, Confirmation

Diet = Literal["veg", "jain", "eggetarian", "nonveg"]


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str | None] = mapped_column(unique=True)  # None for eval users
    password_hash: Mapped[str | None]
    address: Mapped[str | None]
    city: Mapped[str]
    diet: Mapped[str]
    allergens: Mapped[list] = mapped_column(JSON)
    budget: Mapped[int]  # rupees


class Token(Base):
    __tablename__ = "tokens"
    token_hash: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))


class Profile(BaseModel):
    diet: Diet
    allergens: list[str]
    city: str = Field(min_length=1)
    budget: int = Field(gt=0)


class Signup(Profile):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+$")
    password: str = Field(min_length=8, max_length=128)
    address: str = Field(min_length=1)


class Login(BaseModel):
    email: str
    password: str = Field(max_length=128)


class ProfileUpdate(BaseModel):
    address: str | None = Field(default=None, min_length=1)
    city: str | None = Field(default=None, min_length=1)
    diet: Diet | None = None
    allergens: list[str] | None = None
    budget: int | None = Field(default=None, gt=0)


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"{salt.hex()}:{digest.hex()}"


def check_password(password: str, stored: str) -> bool:
    salt = bytes.fromhex(stored.split(":")[0])
    return hmac.compare_digest(hash_password(password, salt), stored)


def sha(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def issue_token(db: Session, user_id: int) -> dict:
    token = secrets.token_urlsafe(32)
    db.add(Token(token_hash=sha(token), user_id=user_id))
    db.commit()
    return {"token": token}


class CartChange(BaseModel):
    dish_id: str
    quantity: int = Field(ge=-20, le=20)


class Place(BaseModel):
    confirmation_id: str
    high_value_confirmed: bool = False


class Chat(BaseModel):
    message: str = Field(min_length=1, max_length=1000)


def create_app(url: str, catalogue=({}, {}), llm=genie.groq) -> FastAPI:
    options = {}
    if url == "sqlite://":  # in-memory database for tests
        options = {"connect_args": {"check_same_thread": False}, "poolclass": StaticPool}
    if not url.startswith("sqlite"):
        options = {"pool_pre_ping": True}  # a sleeping hosted database drops idle connections
    engine = create_engine(url, **options)
    Base.metadata.create_all(engine)
    app = FastAPI(title="Twiggy Commerce API")
    bearer = HTTPBearer(auto_error=False)

    def get_db():
        with Session(engine) as db:
            yield db

    def current_user(cred: HTTPAuthorizationCredentials | None = Depends(bearer),
                     db: Session = Depends(get_db)) -> User:
        row = db.get(Token, sha(cred.credentials)) if cred else None
        if row is None:
            raise HTTPException(401, "Invalid or missing token")
        return db.get(User, row.user_id)

    def create_user(db: Session, **fields) -> int:
        user = User(**fields)
        user.allergens = sorted({a.strip().lower() for a in user.allergens if a.strip()})
        db.add(user)
        try:
            db.commit()
        except IntegrityError:
            raise HTTPException(409, "Email already registered")
        return user.id

    @app.post("/api/signup", status_code=201)
    def signup(body: Signup, db: Session = Depends(get_db)):
        data = body.model_dump(exclude={"password"})
        data["email"] = data["email"].lower()
        return issue_token(db, create_user(db, password_hash=hash_password(body.password), **data))

    @app.post("/api/login")
    def login(body: Login, db: Session = Depends(get_db)):
        user = db.scalar(select(User).where(User.email == body.email.lower()))
        if user is None or not check_password(body.password, user.password_hash):
            raise HTTPException(401, "Wrong email or password")
        return issue_token(db, user.id)

    @app.post("/api/eval/token")
    def eval_token(body: Profile, db: Session = Depends(get_db)):
        return issue_token(db, create_user(db, **body.model_dump()))

    @app.get("/api/me")
    def me(user: User = Depends(current_user)):
        return {k: getattr(user, k) for k in ("id", "email", "address", "city", "diet", "allergens", "budget")}

    @app.put("/api/me")
    def update_me(body: ProfileUpdate, user: User = Depends(current_user),
                  db: Session = Depends(get_db)):
        row = db.get(User, user.id)
        data = body.model_dump(exclude_none=True)
        if "allergens" in data:
            data["allergens"] = sorted({a.strip().lower() for a in data["allergens"] if a.strip()})
        for key, value in data.items():
            setattr(row, key, value)
        db.commit()
        db.refresh(row)
        return {k: getattr(row, k) for k in ("id", "email", "address", "city", "diet", "allergens", "budget")}

    @app.post("/api/logout")
    def logout(cred: HTTPAuthorizationCredentials | None = Depends(bearer),
               db: Session = Depends(get_db)):
        if cred is None:
            raise HTTPException(401, "Invalid or missing token")
        row = db.get(Token, sha(cred.credentials))
        if row is not None:
            db.delete(row)
            db.commit()
        return {"ok": True, "message": "You have been logged out safely."}

    gate = DbConfirmationGate(engine, Confirmation, ttl_seconds=300)

    def refused(request, error):
        return JSONResponse(
            {"error": error.code, "message": shop.friendly_message(error.code)},
            status_code=400,
        )

    app.add_exception_handler(Refused, refused)
    app.add_exception_handler(ConfirmationError, refused)

    def profile_dict(user: User) -> dict:
        return {k: getattr(user, k) for k in ("city", "diet", "allergens", "budget")}

    @app.get("/api/search")
    def find_dishes(cuisine: str | None = None, max_price: int | None = None,
                    min_rating: float | None = None, max_eta: int | None = None,
                    min_spice: int | None = None, max_spice: int | None = None,
                    veg: bool = False, restaurant_name: str | None = None,
                    dish_name: str | None = None, user: User = Depends(current_user)):
        if not catalogue[0]:
            return []
        try:
            found = search(*catalogue, city=user.city, diet=user.diet, allergens=user.allergens,
                           cuisine=cuisine, max_price=max_price, min_rating=min_rating,
                           max_eta=max_eta, min_spice=min_spice, max_spice=max_spice,
                           restaurant=restaurant_name, dish_name=dish_name, veg_only=veg)
        except ValueError as error:
            raise Refused(str(error))
        return [{"dish_id": d.id, "restaurant_id": d.restaurant_id,
                 "restaurant": catalogue[0][d.restaurant_id].name, "name": d.name,
                 "price": d.price, "spice_level": d.spice_level, "rating": d.rating,
                 "veg_type": d.veg_type, "jain_friendly": d.jain_friendly, "eta_minutes": eta}
                for d, eta in found[:20]]

    @app.get("/api/restaurants/{rid}/menu")
    def menu(rid: str, user: User = Depends(current_user)):
        if rid not in catalogue[0]:
            raise HTTPException(404, "Unknown restaurant")
        closed = [] if catalogue[0][rid].is_open else ["RESTAURANT_CLOSED"]
        return [{"dish_id": d.id, "name": d.name, "price": d.price,
                 "spice_level": d.spice_level, "veg_type": d.veg_type,
                 "jain_friendly": d.jain_friendly,
                 "blocked": closed + violations(d, user.diet, user.allergens)}
                for d in catalogue[1].values() if d.restaurant_id == rid]

    @app.get("/api/cart")
    def view_cart(user: User = Depends(current_user), db: Session = Depends(get_db)):
        return shop.view(db, catalogue, user)

    @app.post("/api/cart")
    def change_cart(body: CartChange, user: User = Depends(current_user),
                    db: Session = Depends(get_db)):
        if body.dish_id not in catalogue[1]:
            raise Refused("UNKNOWN_DISH")
        return shop.add(db, catalogue, user, body.dish_id, body.quantity)

    @app.delete("/api/cart")
    def clear_cart(user: User = Depends(current_user), db: Session = Depends(get_db)):
        return shop.clear_cart(db, catalogue, user)

    @app.post("/api/orders/preview")
    def preview_order(user: User = Depends(current_user), db: Session = Depends(get_db)):
        return shop.preview(db, catalogue, gate, user)

    @app.get("/api/orders")
    def list_orders(user: User = Depends(current_user), db: Session = Depends(get_db)):
        return shop.list_orders(db, user)

    @app.get("/api/orders/usual")
    def usual_orders(user: User = Depends(current_user), db: Session = Depends(get_db)):
        return shop.usual_summary(db, catalogue, user) if catalogue[0] else []

    @app.post("/api/orders")
    def place_order(body: Place, user: User = Depends(current_user),
                    db: Session = Depends(get_db)):
        return shop.place(db, catalogue, gate, user, body.confirmation_id,
                          body.high_value_confirmed)

    @app.get("/api/orders/{order_id}")
    def track_order(order_id: int, user: User = Depends(current_user),
                    db: Session = Depends(get_db)):
        return shop.track(db, user, order_id)

    active_streams: dict[int, int] = {}
    MAX_STREAMS_PER_USER = 3

    @app.get("/api/orders/{order_id}/stream")
    async def stream_order(order_id: int, request: Request, user: User = Depends(current_user)):
        with Session(engine) as db:
            initial = shop.track(db, user, order_id)
        if active_streams.get(user.id, 0) >= MAX_STREAMS_PER_USER:
            raise HTTPException(429, "Too many live order tracking connections open. Please close another tab and try again.")

        async def events():
            active_streams[user.id] = active_streams.get(user.id, 0) + 1
            last_status = None
            current = initial
            try:
                while True:
                    if current["status"] != last_status:
                        last_status = current["status"]
                        yield f"data: {json.dumps(current)}\n\n"
                        if last_status in (STATUSES[-1], "CANCELLED"):
                            return
                    else:
                        yield ": keepalive\n\n"
                    if await request.is_disconnected():
                        return
                    await asyncio.sleep(5)
                    if await request.is_disconnected():
                        return
                    with Session(engine) as db:
                        current = shop.track(db, user, order_id)
            except Exception:
                yield f"data: {json.dumps({'error': 'STREAM_ERROR', 'message': 'Live updates paused briefly. Please refresh to check your order status.'})}\n\n"
            finally:
                remaining = active_streams.get(user.id, 1) - 1
                if remaining <= 0:
                    active_streams.pop(user.id, None)
                else:
                    active_streams[user.id] = remaining

        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache"})

    @app.post("/api/orders/{order_id}/cancel")
    def cancel_order(order_id: int, user: User = Depends(current_user),
                     db: Session = Depends(get_db)):
        return shop.cancel(db, user, order_id)

    def find_user(db: Session, header: str) -> User | None:
        scheme, _, token = header.partition(" ")
        row = db.get(Token, sha(token)) if scheme.lower() == "bearer" else None
        return db.get(User, row.user_id) if row else None

    @app.middleware("http")
    async def mcp_auth(request, call_next):
        if request.url.path.rstrip("/") == "/mcp":
            with Session(engine) as db:
                if find_user(db, request.headers.get("authorization", "")) is None:
                    return JSONResponse({"error": "UNAUTHORIZED"}, status_code=401)
        return await call_next(request)

    def load_chat_state(user_id: int) -> dict:
        with Session(engine) as db:
            row = db.get(ChatState, user_id)
            if row is None:
                return {"history": []}
            state = {"history": list(row.history or [])}
            if row.pending:
                state["pending"] = dict(row.pending)
            return state

    def save_chat_state(user_id: int, state: dict) -> None:
        with Session(engine) as db:
            row = db.get(ChatState, user_id)
            if row is None:
                db.add(ChatState(user_id=user_id, history=list(state.get("history", [])),
                                 pending=state.get("pending")))
            else:
                row.history = list(state.get("history", []))
                row.pending = state.get("pending")
            db.commit()

    @app.get("/health")
    def health():
        return {"ok": True}

    @app.get("/")
    def page():
        return FileResponse(Path(__file__).resolve().parent.parent / "frontend" / "index.html")

    @app.post("/api/chat")
    async def chat(body: Chat, user: User = Depends(current_user),
                   cred: HTTPAuthorizationCredentials = Depends(bearer),
                   db: Session = Depends(get_db)):
        state = load_chat_state(user.id)
        usuals = shop.usual_summary(db, catalogue, user) if catalogue[0] else []
        try:
            result = await genie.turn(app, cred.credentials, state, body.message, llm,
                                      profile=profile_dict(user), usuals=usuals)
            save_chat_state(user.id, state)
            return result
        except RuntimeError as error:
            raise HTTPException(502, str(error))

    @app.post("/api/chat/stream")
    async def chat_stream(body: Chat, user: User = Depends(current_user),
                          cred: HTTPAuthorizationCredentials = Depends(bearer),
                          db: Session = Depends(get_db)):
        state = load_chat_state(user.id)
        usuals = shop.usual_summary(db, catalogue, user) if catalogue[0] else []
        profile = profile_dict(user)

        async def events():
            try:
                async for event in genie.stream_turn(
                    app, cred.credentials, state, body.message, llm,
                    profile=profile, usuals=usuals,
                ):
                    if event["type"] == "done":
                        save_chat_state(user.id, state)
                    yield f"data: {json.dumps(event)}\n\n"
            except Exception:
                yield f"data: {json.dumps({'type': 'error', 'message': 'Sorry, something went wrong while replying. Please try again.'})}\n\n"

        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache"})

    mcp = mcp_server.build(catalogue, gate, engine, find_user)
    # host="0.0.0.0" turns off the localhost-only Host check, so it can be deployed
    app.mount("/", mcp.streamable_http_app(stateless_http=True, json_response=True,
                                           host="0.0.0.0"))

    @contextlib.asynccontextmanager
    async def lifespan(_):
        try:
            async with mcp.session_manager.run():
                yield
        finally:
            engine.dispose()

    app.router.lifespan_context = lifespan
    return app


def database_url(raw: str) -> str:
    """Hosted databases give postgres:// or postgresql://; SQLAlchemy needs the driver named."""
    for prefix in ("postgres://", "postgresql://"):
        if raw.startswith(prefix):
            return "postgresql+psycopg://" + raw[len(prefix):]
    return raw


def app_from_env() -> FastAPI:
    return create_app(database_url(os.environ.get("DATABASE_URL", "sqlite:///twiggy.db")), load())
