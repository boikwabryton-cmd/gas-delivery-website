import json
import os
import re
import threading
import uuid
import anthropic
from flask import Flask, jsonify, render_template, request
from flask_cors import CORS
from dotenv import load_dotenv

load_dotenv()

app = Flask(__name__)
CORS(app)

order_gas = {
    "pro-gas": "available",
    "men-gas": "available",
    "africa-gas": "available",
    "watu-gas": "available",
}

gas_refil_price_and_full_set = {
    "pro-gas": {"refil": 1400, "full-set": 1900},
    "men-gas": {"refil": 1300, "full-set": 1700},
    "africa-gas": {"refil": 1200, "full-set": 1500},
    "watu-gas": {"refil": 1000, "full-set": 1400},
}

PACKAGE_ALIASES = {
    "refil": "refil",
    "refill": "refil",
    "full-set": "full-set",
    "full set": "full-set",
    "fullset": "full-set",
}

tickets = []
tickets_lock = threading.Lock()
conversations = {}
conversations_lock = threading.Lock()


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
    if slug in order_gas:
        return slug
    # Handle inputs like "progas" -> "pro-gas"
    if slug.endswith("gas") and not slug.endswith("-gas"):
        hyphenated = f"{slug[:-3]}-gas"
        if hyphenated in order_gas:
            return hyphenated
    # Handle inputs like "pro" -> "pro-gas"
    with_suffix = f"{slug}-gas"
    if with_suffix in order_gas:
        return with_suffix
    return slug


def normalize_package_type(package_type):
    raw = re.sub(r"\s+", " ", str(package_type or "").strip().lower())
    return PACKAGE_ALIASES.get(raw, raw)


def check_order_gas(gas_name):
    real_gas = normalize_gas_name(gas_name)
    if real_gas in order_gas and order_gas[real_gas] == "available":
        return f"{real_gas} is available. Would you like a refil or full-set?"
    if real_gas in order_gas:
        return f"{real_gas} is currently {order_gas[real_gas]}."
    available = ", ".join(k for k, v in order_gas.items() if v == "available")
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

    if key not in gas_refil_price_and_full_set or order_gas.get(key) != "available":
        return {"error": "Invalid or unavailable gas brand"}
    if pkg not in ("refil", "full-set"):
        return {"error": "Invalid package type. Choose 'refil' or 'full-set'"}
    if not clean_phone:
        return {"error": "Phone number is required"}
    if not clean_location:
        return {"error": "Delivery location is required"}

    ticket = {
        "ticket_id": f"TKT-{uuid.uuid4().hex[:6].upper()}",
        "gas_name": key,
        "package_type": pkg,
        "price": gas_refil_price_and_full_set[key][pkg],
        "phone": clean_phone,
        "location": clean_location,
        "status": "Pending",
    }
    with tickets_lock:
        tickets.append(ticket)
    return ticket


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
    "You are a warm, helpful assistant for Osongo Gas Refill. "
    "Available gas brands are pro-gas, men-gas, africa-gas, and watu-gas. "
    "Help customers check gas availability, share refil and full-set prices, "
    "collect their gas choice, refil/full-set option, phone number, and delivery location, "
    "and call create_ticket only when all four details have been clearly provided."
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
    """Accept optional client-supplied [{"role": "user"|"assistant", "content": "..."}] history."""
    cleaned = []
    if not isinstance(raw_history, list):
        return cleaned
    for item in raw_history[-20:]:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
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
    return render_template("manager.html")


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
                        "Add ANTHROPIC_API_KEY to your .env file or environment."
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
                f"Your order ticket {t['ticket_id']} for {t['gas_name']} ({t['package_type']}) "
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
    with tickets_lock:
        return jsonify(list(tickets))


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
