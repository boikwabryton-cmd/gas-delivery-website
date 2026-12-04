import anthropic
import os
import uuid
from flask import Flask, request, jsonify, render_template
from flask_cors import CORS
from dotenv import load_dotenv



load_dotenv()
app = Flask(__name__)
CORS(app)
client = anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))

@app.route("/")
def home():
    return render_template("index.html")


order_gas = {
    "pro-gas": "available ",
    "men-gas": "available ",
    "africa-gas": "available",
    "watu-gas": "available"
}

gas_refil_price_and_full_set= {
    "pro-gas": {"refil":1400, "full-set": 1900},
    "men-gas": {"refil":1300, "full-set": 1700},
    "africa-gas": {"refil":1200, "full-set": 1500},
    "watu-gas": {"refil":1000, "full-set": 1400}
}

tickets = []

@app.route("/api/gas", methods=["POST"])
def check_order_gas(gas_name):
    real_gas = gas_name.strip().upper()
    if real_gas in order_gas:
        return jsonify (f"{real_gas} available, would you like to refil or ful-set")
    return jsonify ("odered gas not available <->")

def gas_refil_price_and_full_set(gas_name):
    check_gas = gas_name.strip().upper()
    if check_gas in gas_price:
        gas_price = gas_refil_price_and_full_set[check_gas]
        return jsonify (f"{check_gas} has the shared prices of {gas_price["refil"]}, {gas_price["full_set"]}")
    return jsonify ("ordered gas unavailabel <->")


def create_ticket(gas_name, package_type, phone, location):
    key = gas_name.strip().lower()
    pkg = package_type.strip().lower()
    if key not in gas_refil_price_and_full_set or pkg not in ("refil", "full-set"):
        return {"error": "Invalid gas or package type"}

    ticket = {
        "ticket_id": f"TKT-{uuid.uuid4().hex[:6].upper()}",
        "gas_name": key,
        "package_type": pkg,
        "price": gas_refil_price_and_full_set[key][pkg],
        "phone": phone.strip(),
        "location": location.strip(),
        "status": "Pending",
    }
    tickets.append(ticket)
    return ticket





tools = [
    {
        "name": "check_order_gas",
        "description": "check if the ordered gas is available",
        "input_schema": {
            "type":"object",
            "properties":{
                "order_gas":{
                    "type":"string",
                    "description":"order_gas such as pro-gas, men-gas"
                }
            },
        "required":["gas_name"]
        }
    },
    {
    "name": "gas_refil_price_and_full_set",
    'desciption': "check the gas filling price and full set price of the ordered gas",
    "input_schema":{
        "type":"object",
        "properties":{
            "gas_refil_price_and_full_set":{
                "type":"string",
                "description":"the ordered gas and there prices eg pro-gas, men-gas"
            }
        },
        'required': ["gas_name"]
    }
    },
    {
        "name": "create_ticket",
        "description": "Save an order ticket once gas, package_type, phone, and location are given",
        "input_schema": {
            "type": "object",
            "properties": {
                "gas_name": {"type": "string"},
                "package_type": {"type": "string", "description": "refil or full-set"},
                "phone": {"type": "string"},
                "location": {"type": "string"},
            },
            "required": ["gas_name", "package_type", "phone", "location"],
        }
    }
]

system_prompt =( "You are a warm, helpful assistant for Osongo Gas Refill. "
    "Help customers check gas availability, share refil and full-set prices, "
    "collect their gas choice, refil/full-set option, phone number, and location, "
    "and raise a ticket when all details are provided."
)

customer_question =input("welcome at osongo gas refil, what would you like to inquire today?")

messages = [{"role": "user", "content": customer_question}]

response = client.messages.create(
    model = "claude-haiku-4-5",
    max_tokens = 200,
    system = system_prompt,
    messages = messages
)

if response.stop_reason == "tool_use":
    print("AI agent trigered tool use !")

    for content_block in response.content:
        f_name = content_block.name
        f_input = content_block.input
        product = f_input.get("gas name")

        if f_name == order_gas:
            result = check_order_gas()
        elif f_name == gas_refil_price_and_full_set:
            result = gas_refil_price_and_full_set()
        else:
            result = "unknown tool"

        print(f"results: {result}")




























