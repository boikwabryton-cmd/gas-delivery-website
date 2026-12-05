from datetime import datetime, timezone
import json
import os
import re
import sqlite3
import threading
import uuid
import anthropic
from flask import Flask, jsonify, render_template, request
from flask_cors import CORS
from dotenv import load_dotenv

load_dotenv()

app = Flask(__name__)
CORS(app)

DB_PATH = os.environ.get(
    "OSONGO_DB_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "osongo_gas.db"),
)

DEFAULT_ORDER_GAS = {
    "pro-gas": "available",
    "men-gas": "available",
    "africa-gas": "available",
    "watu-gas": "available",
}

# Refill prices ranging from KES 1,150 to KES 1,250
gas_refil_price_and_full_set = {
    "pro-gas": {"refil": 1250, "full-set": 1850},
    "men-gas": {"refil": 1220, "full-set": 1750},
    "africa-gas": {"refil": 1180, "full-set": 1650},
    "watu-gas": {"refil": 1150, "full-set": 1550},
}

PACKAGE_ALIASES = {
    "refil": "refil",
    "refill": "refil",
    "full-set": "full-set",
    "full set": "full-set",
    "fullset": "full-set",
}

VALID_TICKET_STATUSES = ("Pending", "Dispatched", "Delivered", "Cancelled")

db_lock = threading.Lock()
conversations = {}
conversations_lock = threading.Lock()


def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with db_lock, get_db() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS stock (
                gas_name TEXT PRIMARY KEY,
                status TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS tickets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticket_id TEXT UNIQUE NOT NULL,
                gas_name TEXT NOT NULL,
                package_type TEXT NOT NULL,
                price INTEGER NOT NULL,
                phone TEXT NOT NULL,
                location TEXT NOT NULL,
                status TEXT NOT NULL,
                rider TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        for brand, status in DEFAULT_ORDER_GAS.items():
            conn.execute(
                "INSERT OR IGNORE INTO stock (gas_name, status) VALUES (?, ?)",
                (brand, status),
            )
        conn.commit()


init_db()


def get_stock_map():
    with db_lock, get_db() as conn:
        rows = conn.execute("SELECT gas_name, status FROM stock").fetchall()
    stock = dict(DEFAULT_ORDER_GAS)
    for row in rows:
        stock[row["gas_name"]] = row["status"]
    return stock


def set_stock_status(gas_name, status):
    with db_lock, get_db() as conn:
        conn.execute(
            "INSERT INTO stock (gas_name, status) VALUES (?, ?) "
            "ON CONFLICT(gas_name) DO UPDATE SET status = excluded.status",
            (gas_name, status),
        )
        conn.commit()


def check_manager_pin():
    """If MANAGER_PIN is set in Render/env, require X-Manager-Pin header for manager actions."""
    expected_pin = (os.getenv("MANAGER_PIN") or "").strip()
    if not expected_pin:
        return True
    provided = (request.headers.get("X-Manager-Pin") or "").strip()
    return provided == expected_pin


def get_anthropic_client():
    api_key = (os.getenv("ANTHROPIC_API_KEY") or "").strip()
    if not api_key:
        return None
    return anthropic.Anthropic(api_key=api_key)


def normalize_gas_name(gas_name):
    raw = str(gas_name or "").strip().lower()
    if not raw:
        return ""
    slug = re.sub(r"[\s_]+", "-", raw)
    if slug in DEFAULT_ORDER_GAS:
        return slug
    if slug.endswith("gas") and not slug.endswith("-gas"):
        hyphenated = f"{slug[:-3]}-gas"
        if hyphenated in DEFAULT_ORDER_GAS:
            return hyphenated
    with_suffix = f"{slug}-gas"
    if with_suffix in DEFAULT_ORDER_GAS:
        return with_suffix
    return slug


def normalize_package_type(package_type):
    raw = re.sub(r"\s+", " ", str(package_type or "").strip().lower())
    return PACKAGE_ALIASES.get(raw, raw)


def check_order_gas(gas_name):
    real_gas = normalize_gas_name(gas_name)
    stock = get_stock_map()
    if real_gas in stock and stock[real_gas] == "available":
        return f"{real_gas} is available at Osongo Gas Deliveries. Would you like a refil or full-set?"
    if real_gas in stock:
        return f"{real_gas} is currently {stock[real_gas]}."
    available = ", ".join(k for k, v in stock.items() if v == "available")
    return f"Ordered gas not available. Available options: {available}."


def gas_refil_price_and_full_set_info(gas_name):
    check_gas = normalize_gas_name(gas_name)
    if check_gas in gas_refil_price_and_full_set:
        prices = gas_refil_price_and_full_set[check_gas]
        return (
            f"{check_gas} prices — refil: KES {prices['refil']}, "
            f"full-set: KES {prices['full-set']}"
        )
    return "Ordered gas unavailable"


def create_ticket(gas_name, package_type, phone, location):
    key = normalize_gas_name(gas_name)
    pkg = normalize_package_type(package_type)
    clean_phone = str(phone or "").strip()
    clean_location = str(location or "").strip()
    stock = get_stock_map()

    if key not in gas_refil_price_and_full_set or stock.get(key) != "available":
        return {"error": "Invalid or unavailable gas brand"}
    if pkg not in ("refil", "full-set"):
        return {"error": "Invalid package type. Choose 'refil' or 'full-set'"}
    if not clean_phone:
        return {"error": "Phone number is required"}
    if not clean_location:
        return {"error": "Delivery location is required"}

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    ticket = {
        "ticket_id": f"TKT-{uuid.uuid4().hex[:6].upper()}",
        "gas_name": key,
        "package_type": pkg,
        "price": gas_refil_price_and_full_set[key][pkg],
        "phone": clean_phone,
        "location": clean_location,
        "status": "Pending",
        "rider": "",
        "created_at": now_iso,
        "updated_at": now_iso,
    }
    with db_lock, get_db() as conn:
        conn.execute(
            """
            INSERT INTO tickets (
                ticket_id, gas_name, package_type, price, phone, location, status, rider, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ticket["ticket_id"],
                ticket["gas_name"],
                ticket["package_type"],
                ticket["price"],
                ticket["phone"],
                ticket["location"],
                ticket["status"],
                ticket["rider"],
                ticket["created_at"],
                ticket["updated_at"],
            ),
        )
        conn.commit()
    return ticket


def list_all_tickets():
    with db_lock, get_db() as conn:
        rows = conn.execute(
            """
            SELECT ticket_id, gas_name, package_type, price, phone, location, status, rider, created_at, updated_at
            FROM tickets
            ORDER BY id ASC
            """
        ).fetchall()
    return [dict(r) for r in rows]


def clear_all_tickets():
    with db_lock, get_db() as conn:
        conn.execute("DELETE FROM tickets")
        for brand, status in DEFAULT_ORDER_GAS.items():
            conn.execute(
                "INSERT OR REPLACE INTO stock (gas_name, status) VALUES (?, ?)",
                (brand, status),
            )
        conn.commit()


tools = [
    {
        "name": "check_order_gas",
        "description": "Check if the ordered gas is available",
        "input_schema": {
            "type": "object",
            "properties": {
                "gas_name": {
                    "type": "string",
                    "description": "Gas name such as pro-gas, men-gas, africa-gas, watu-gas",
                }
            },
            "required": ["gas_name"],
        },
    },
    {
        "name": "gas_refil_price_and_full_set_info",
        "description": "Check the gas refil price and full-set price of the ordered gas",
        "input_schema": {
            "type": "object",
            "properties": {
                "gas_name": {
                    "type": "string",
                    "description": "Gas name such as pro-gas, men-gas, africa-gas, watu-gas",
                }
            },
            "required": ["gas_name"],
        },
    },
    {
        "name": "create_ticket",
        "description": "Save an order ticket once gas_name, package_type, phone, and location are all provided by the customer",
        "input_schema": {
            "type": "object",
            "properties": {
                "gas_name": {
                    "type": "string",
                    "description": "Gas brand: pro-gas, men-gas, africa-gas, or watu-gas",
                },
                "package_type": {
                    "type": "string",
                    "enum": ["refil", "full-set"],
                    "description": "Either 'refil' or 'full-set'",
                },
                "phone": {"type": "string", "description": "Customer phone number"},
                "location": {"type": "string", "description": "Customer delivery location"},
            },
            "required": ["gas_name", "package_type", "phone", "location"],
        },
    },
]

system_prompt = (
    "You are a warm, helpful assistant for Osongo Gas Deliveries. "
    "Available gas brands are pro-gas (refil KES 1250, full-set KES 1850), "
    "men-gas (refil KES 1220, full-set KES 1750), "
    "africa-gas (refil KES 1180, full-set KES 1650), and "
    "watu-gas (refil KES 1150, full-set KES 1550). "
    "Help customers check gas availability, share refil and full-set prices, "
    "collect their gas choice, refil/full-set option, phone number, and delivery location, "
    "and call create_ticket only when all four details have been clearly provided."
    "any question that is above your capacity say, please contact supplier via whatsapp or call via line ;0741756028"
)


def execute_tool(name, args):
    args = args or {}
    if name == "check_order_gas":
        return check_order_gas(args.get("gas_name", ""))
    if name == "gas_refil_price_and_full_set_info":
        return gas_refil_price_and_full_set_info(args.get("gas_name", ""))
    if name == "create_ticket":
        result = create_ticket(
            args.get("gas_name", ""),
            args.get("package_type", ""),
            args.get("phone", ""),
            args.get("location", ""),
        )
        return json.dumps(result)
    return json.dumps({"error": f"Unknown tool: {name}"})


def sanitize_history(raw_history):
    cleaned = []
    if not isinstance(raw_history, list):
        return cleaned
    for item in raw_history[-20:]:
        if not isinstance(item, dict):
            continue
        role = item.get("role"),
        content = item.get("content")
        if role in ("user", "assistant") and isinstance(content, str) and content.strip():
            if cleaned and cleaned[-1]["role"] == role:
                cleaned[-1]["content"] += f"\n{content.strip()}"
            else:
                cleaned.append({"role": role, "content": content.strip()})
    if cleaned and cleaned[0]["role"] != "user":
        cleaned = cleaned[1:]
    return cleaned


@app.route("/")
def home():
    return render_template("index.html")


@app.route("/manager")
@app.route("/admin")
def manager_portal():
    pin_required = bool((os.getenv("MANAGER_PIN") or "").strip())
    return render_template("manager.html", pin_required=pin_required)


@app.route("/api/gas", methods=["POST"])
def api_gas():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = {}

    raw_message = data.get("message")
    customer_question = raw_message.strip() if isinstance(raw_message, str) else ""
    if not customer_question:
        return jsonify({"error": "Message is required"}), 400

    client = get_anthropic_client()
    if client is None:
        return (
            jsonify(
                {
                    "error": (
                        "ANTHROPIC_API_KEY is not configured. "
                        "Add ANTHROPIC_API_KEY to your .env file or Render Environment."
                    )
                }
            ),
            503,
        )

    session_id = str(data.get("session_id") or "").strip()
    if session_id:
        with conversations_lock:
            history = list(conversations.get(session_id, []))
    else:
        history = sanitize_history(data.get("history"))

    if history and history[-1]["role"] == "user":
        history[-1] = {
            "role": "user",
            "content": f"{history[-1]['content']}\n{customer_question}",
        }
        messages = history
    else:
        messages = history + [{"role": "user", "content": customer_question}]

    created_tickets = []
    max_tool_rounds = 5

    try:
        response = None
        for _ in range(max_tool_rounds):
            response = client.messages.create(
                model="claude-haiku-4-5",
                max_tokens=512,
                system=system_prompt,
                tools=tools,
                messages=messages,
            )

            if response.stop_reason != "tool_use":
                break

            tool_results = []
            for block in response.content:
                if block.type == "tool_use":
                    result_str = execute_tool(block.name, block.input)
                    if block.name == "create_ticket":
                        try:
                            parsed = json.loads(result_str)
                            if "ticket_id" in parsed:
                                created_tickets.append(parsed)
                        except ValueError:
                            pass
                    tool_results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": block.id,
                            "content": result_str,
                        }
                    )

            messages.append({"role": "assistant", "content": response.content})
            messages.append({"role": "user", "content": tool_results})

        reply = "".join(
            b.text for b in (response.content if response else []) if getattr(b, "type", "") == "text"
        ).strip()

        if not reply and created_tickets:
            t = created_tickets[-1]
            reply = (
                f"Your Osongo Gas Deliveries ticket {t['ticket_id']} for {t['gas_name']} ({t['package_type']}) "
                f"at KES {t['price']} has been created and is {t['status']}."
            )

        if session_id and reply:
            with conversations_lock:
                stored = conversations.get(session_id, [])
                stored.append({"role": "user", "content": customer_question})
                stored.append({"role": "assistant", "content": reply})
                conversations[session_id] = stored[-20:]

        payload = {"reply": reply}
        if created_tickets:
            payload["tickets"] = created_tickets
        if session_id:
            payload["session_id"] = session_id
        return jsonify(payload)

    except anthropic.AuthenticationError:
        return jsonify({"error": "Invalid ANTHROPIC_API_KEY."}), 401
    except anthropic.RateLimitError:
        return jsonify({"error": "Rate limit reached. Please try again shortly."}), 429
    except anthropic.APIError as exc:
        return jsonify({"error": f"AI service error: {exc.message}"}), 502


@app.route("/api/catalog", methods=["GET"])
def api_catalog():
    stock = get_stock_map()
    catalog = [
        {
            "id": key,
            "status": stock.get(key, "unavailable"),
            "refil_price": prices["refil"],
            "full_set_price": prices["full-set"],
        }
        for key, prices in gas_refil_price_and_full_set.items()
    ]
    return jsonify(catalog)


@app.route("/api/catalog/<gas_name>", methods=["PATCH"])
def api_update_catalog_stock(gas_name):
    if not check_manager_pin():
        return jsonify({"error": "Invalid Manager PIN"}), 401

    key = normalize_gas_name(gas_name)
    if key not in DEFAULT_ORDER_GAS:
        return jsonify({"error": "Unknown gas brand"}), 404

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = {}

    new_status = str(data.get("status") or "").strip().lower()
    if new_status not in ("available", "out of stock"):
        return jsonify({"error": "Status must be 'available' or 'out of stock'"}), 400

    set_stock_status(key, new_status)
    return jsonify({"id": key, "status": new_status})


@app.route("/api/ticket", methods=["POST"])
def api_create_ticket():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = {}

    ticket = create_ticket(
        data.get("gas_name", ""),
        data.get("package_type", ""),
        data.get("phone", ""),
        data.get("location", ""),
    )
    if "error" in ticket:
        return jsonify(ticket), 400
    return jsonify(ticket), 201


@app.route("/api/tickets", methods=["GET"])
def api_get_tickets():
    return jsonify(list_all_tickets())


@app.route("/api/ticket/<ticket_id>", methods=["PATCH"])
def api_update_ticket(ticket_id):
    if not check_manager_pin():
        return jsonify({"error": "Invalid Manager PIN"}), 401

    clean_id = str(ticket_id or "").strip().upper()
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = {}

    new_status = data.get("status")
    rider = data.get("rider")

    if new_status is not None and new_status not in VALID_TICKET_STATUSES:
        return (
            jsonify(
                {
                    "error": f"Invalid status. Allowed: {', '.join(VALID_TICKET_STATUSES)}"
                }
            ),
            400,
        )

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    with db_lock, get_db() as conn:
        existing = conn.execute(
            "SELECT * FROM tickets WHERE ticket_id = ?", (clean_id,)
        ).fetchone()
        if not existing:
            return jsonify({"error": "Ticket not found"}), 404

        updated_status = new_status if new_status is not None else existing["status"]
        updated_rider = rider.strip() if isinstance(rider, str) else existing["rider"]
        conn.execute(
            "UPDATE tickets SET status = ?, rider = ?, updated_at = ? WHERE ticket_id = ?",
            (updated_status, updated_rider, now_iso, clean_id),
        )
        conn.commit()
        updated = conn.execute(
            "SELECT ticket_id, gas_name, package_type, price, phone, location, status, rider, created_at, updated_at "
            "FROM tickets WHERE ticket_id = ?",
            (clean_id,),
        ).fetchone()
    return jsonify(dict(updated))


@app.route("/api/ticket/<ticket_id>", methods=["DELETE"])
def api_delete_ticket(ticket_id):
    if not check_manager_pin():
        return jsonify({"error": "Invalid Manager PIN"}), 401

    clean_id = str(ticket_id or "").strip().upper()
    with db_lock, get_db() as conn:
        cur = conn.execute("DELETE FROM tickets WHERE ticket_id = ?", (clean_id,))
        conn.commit()
        if cur.rowcount == 0:
            return jsonify({"error": "Ticket not found"}), 404
    return jsonify({"deleted": clean_id})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
