"""Cart and order rules. REST uses these now; MCP tools will call the same functions."""
import time
from collections import Counter
from datetime import datetime, timedelta, timezone

from sqlalchemy import JSON, ForeignKey, select, update
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from backend.catalogue import Refused, violations
from backend.confirmation import HIGH_VALUE_PAISE, ConfirmationError, Line, total_paise
from backend.lifecycle import STATUSES, next_status

IST = timezone(timedelta(hours=5, minutes=30))
STEP_SECONDS = 60  # ASSUMPTION: simulator moves one status per minute
MAX_ITEM_QTY = 50  # cumulative cap per dish line in cart

FRIENDLY_MESSAGES = {
    "ALLERGEN": "This dish contains an ingredient you're allergic to, so I kept it out of your cart for your safety.",
    "DIET": "This dish doesn't match your dietary preference, so I didn't add it to your cart.",
    "UNKNOWN_ALLERGEN": "I couldn't safely verify one of your listed allergens against our menu data, so I paused this item to keep you safe.",
    "RESTAURANT_CLOSED": "Sorry, this restaurant is currently closed and isn't accepting orders right now.",
    "DIFFERENT_RESTAURANT": "Your cart already has items from another restaurant. Please finish or clear that cart before switching restaurants.",
    "UNKNOWN_DISH": "Sorry, I couldn't find that dish on our menu.",
    "UNKNOWN_RESTAURANT": "Sorry, I couldn't find that restaurant.",
    "UNKNOWN_CITY": "Sorry, Twiggy isn't available in that city yet.",
    "UNKNOWN_ORDER": "Sorry, I couldn't find that order on your account.",
    "INVALID_CART": "Your cart is currently empty. Please add a dish before previewing your order.",
    "UNKNOWN_CONFIRMATION": "I couldn't verify that order confirmation. Please ask for a fresh preview and try again.",
    "EXPIRED": "That order preview has expired. Please preview your cart again before placing the order.",
    "CART_CHANGED": "Your cart changed after the last preview. Please review a fresh preview before confirming.",
    "HIGH_VALUE_NEEDS_SECOND_YES": "Because this order is above Rs 2,000, please confirm one more time before I place it.",
    "ALREADY_DELIVERED": "This order has already been delivered, so it can no longer be cancelled. If something went wrong, please contact support and we'll be happy to help.",
    "TOO_LATE_TO_CANCEL": "This order can no longer be cancelled. Please contact support if you need help.",
    "INVALID_FILTER": "Please check your search filters — prices must be positive, and ratings or spice levels must be within valid ranges.",
    "CART_LIMIT_EXCEEDED": "You can add up to 50 of the same dish per order. Please reduce the quantity or place a separate order.",
    "UNAUTHORIZED": "Please log in again so I can access your account safely.",
}

CANCEL_MESSAGES = {
    "PLACED": "Your order has been cancelled. No worries at all — let me know if you'd like something else!",
    "ACCEPTED": "Your order has been cancelled. We've let the restaurant know right away.",
    "PREPARING": "Your order has been cancelled. Since it was already being prepared, we've asked the restaurant to stop.",
    "OUT_FOR_DELIVERY": "Your order has been cancelled. Since it was already on the way to your doorstep, we've notified our delivery partner to cancel the handoff.",
}


def friendly_message(code: str) -> str:
    return FRIENDLY_MESSAGES.get(code, "Sorry, I couldn't complete that request right now. Please try again.")


class Base(DeclarativeBase):
    pass


class CartItem(Base):
    __tablename__ = "cart_items"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    dish_id: Mapped[str] = mapped_column(primary_key=True)
    quantity: Mapped[int]


class Order(Base):
    __tablename__ = "orders"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    items: Mapped[list] = mapped_column(JSON)
    total: Mapped[int]  # rupees
    placed_at: Mapped[float]
    cancelled: Mapped[bool] = mapped_column(default=False)


class Confirmation(Base):
    __tablename__ = "confirmations"
    id: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[str]
    fingerprint: Mapped[str]
    expires_at: Mapped[float]
    used: Mapped[bool] = mapped_column(default=False)


class ChatState(Base):
    __tablename__ = "chat_states"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    history: Mapped[list] = mapped_column(JSON, default=list)
    pending: Mapped[dict | None] = mapped_column(JSON, default=None)


def rows(db, user):
    query = select(CartItem).where(CartItem.user_id == user.id).order_by(CartItem.dish_id)
    return list(db.scalars(query))


def check(catalogue, user, dish_id):
    restaurants, dishes = catalogue
    dish = dishes.get(dish_id)
    if dish is None:
        raise Refused("UNKNOWN_DISH")
    if not restaurants[dish.restaurant_id].is_open:
        raise Refused("RESTAURANT_CLOSED")
    found = violations(dish, user.diet, user.allergens)
    if found:
        raise Refused(found[0])
    return dish


def view(db, catalogue, user):
    items = [{"dish_id": c.dish_id, "name": catalogue[1][c.dish_id].name,
              "quantity": c.quantity, "price": catalogue[1][c.dish_id].price}
             for c in rows(db, user)]
    total = sum(i["price"] * i["quantity"] for i in items)
    return {"items": items, "total": total, "over_budget": total > user.budget}


def add(db, catalogue, user, dish_id, quantity):
    """Add to the cart; a negative quantity reduces it."""
    item = db.get(CartItem, (user.id, dish_id))
    new = (item.quantity if item else 0) + quantity
    if new <= 0:
        if item:
            db.delete(item)
    else:
        if new > MAX_ITEM_QTY:
            raise Refused("CART_LIMIT_EXCEEDED")
        dish = check(catalogue, user, dish_id) if quantity > 0 else catalogue[1][dish_id]
        others = {catalogue[1][c.dish_id].restaurant_id for c in rows(db, user)}
        if others - {dish.restaurant_id}:  # ASSUMPTION: one restaurant per cart
            raise Refused("DIFFERENT_RESTAURANT")
        if item:
            item.quantity = new
        else:
            db.add(CartItem(user_id=user.id, dish_id=dish_id, quantity=new))
    db.commit()
    return view(db, catalogue, user)


def clear_cart(db, catalogue, user):
    for item in rows(db, user):
        db.delete(item)
    db.commit()
    return view(db, catalogue, user)


def lines(db, catalogue, user):
    """Cart as priced lines, with every safety rule checked again."""
    return [Line(c.dish_id, c.quantity, check(catalogue, user, c.dish_id).price * 100)
            for c in rows(db, user)]


def preview(db, catalogue, gate, user):
    priced = lines(db, catalogue, user)
    cid = gate.preview(str(user.id), priced)
    return view(db, catalogue, user) | {
        "confirmation_id": cid,
        "high_value": total_paise(priced) > HIGH_VALUE_PAISE,
    }


def place(db, catalogue, gate, user, cid, high_value_confirmed=False, now=time.time):
    cart = lines(db, catalogue, user)
    gate.consume(cid, str(user.id), cart, high_value_confirmed)
    order = Order(user_id=user.id, items=view(db, catalogue, user)["items"],
                  total=total_paise(cart) // 100, placed_at=now())
    db.add(order)
    for item in rows(db, user):
        db.delete(item)
    db.commit()
    return track(db, user, order.id, now)


def find(db, user, order_id):
    order = db.get(Order, order_id)
    if order is None or order.user_id != user.id:
        raise Refused("UNKNOWN_ORDER")
    return order


def order_dict(order, now=time.time):
    status = STATUSES[0]
    elapsed = max(0, int((now() - order.placed_at) // STEP_SECONDS))
    for _ in range(elapsed):
        status = next_status(status)
        if status == STATUSES[-1]:
            break
    return {"order_id": order.id, "total": order.total, "items": order.items,
            "placed_at": datetime.fromtimestamp(order.placed_at, IST).strftime("%d %b %Y, %I:%M %p IST"),
            "status": "CANCELLED" if order.cancelled else status}


def track(db, user, order_id, now=time.time):
    return order_dict(find(db, user, order_id), now)


def list_orders(db, user, limit: int = 20, now=time.time):
    query = select(Order).where(Order.user_id == user.id).order_by(Order.id.desc()).limit(limit)
    return [order_dict(o, now) for o in db.scalars(query)]


def usual_summary(db, catalogue, user, limit: int = 3):
    """Top previously ordered dishes for this user (G2 preference memory)."""
    restaurants, dishes = catalogue
    query = select(Order).where(Order.user_id == user.id, Order.cancelled.is_(False))
    counts = Counter()
    for order in db.scalars(query):
        for item in order.items:
            counts[item["dish_id"]] += item["quantity"]
    result = []
    for dish_id, qty in counts.most_common(limit * 2):
        dish = dishes.get(dish_id)
        if dish is None:
            continue
        r = restaurants[dish.restaurant_id]
        if not r.is_open or violations(dish, user.diet, user.allergens):
            continue
        result.append({"dish_id": dish.id, "name": dish.name, "restaurant": r.name,
                       "price": dish.price, "times_ordered": qty})
        if len(result) >= limit:
            break
    return result


def cancel(db, user, order_id, now=time.time):
    ts = now()
    order = find(db, user, order_id)
    current = order_dict(order, lambda: ts)["status"]
    if current == "CANCELLED":
        return order_dict(order, lambda: ts) | {
            "message": "This order was already cancelled earlier. No further action is needed."
        }
    if current == STATUSES[-1]:  # DELIVERED
        raise Refused("ALREADY_DELIVERED")
    cutoff = ts - (len(STATUSES) - 1) * STEP_SECONDS
    res = db.execute(
        update(Order)
        .where(Order.id == order.id, Order.user_id == user.id,
               Order.cancelled.is_(False), Order.placed_at > cutoff)
        .values(cancelled=True)
    )
    db.commit()
    db.refresh(order)
    if res.rowcount != 1:
        if order.cancelled:
            return order_dict(order, lambda: ts) | {
                "message": "This order was already cancelled earlier. No further action is needed."
            }
        raise Refused("ALREADY_DELIVERED")
    return order_dict(order, lambda: ts) | {"message": CANCEL_MESSAGES[current]}
