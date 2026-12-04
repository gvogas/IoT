# Test data, so you can try the app without the hardware or real sales.
# Run from the src folder: python -m tools.test_data
# It asks which of these to do:
#   1. Send fake sensor readings over MQTT (pretends to be the ESP32s and the MSP01)
#   2. Add 7 days of fake readings to the fridge charts
#   3. Replace the database with demo data (products, sales, readings). Customer accounts are kept
import math
import os
import random
import shutil
import sqlite3
import time
from datetime import datetime, timedelta
from decimal import Decimal

import paho.mqtt.client as mqtt

from config import DB_PATH, MQTT_BROKER, MQTT_PASSWORD, MQTT_PORT, MQTT_USERNAME, MSP01_ENABLED, MSP01_FRIDGE_ID, MSP01_TOPIC
from models.checkout import GST_RATE, POINTS_PER_STEP, POINTS_STEP, QST_RATE, tax_for
from models.database import DATE_FORMAT, connect
from tools import init_database

# Seconds between fake sensor readings
SEND_EVERY = 5

# The starting temperature of each ESP32 fridge
START_TEMPS = {1: 4.0, 2: 6.0}

# The starting temperature of the MSP01 (in Fridge 3)
MSP01_START_TEMP = 5.0

# How many days of fridge readings to make
DAYS = 7

# The normal temperature of each fridge (fridge number: °C). Set the limits a bit above these to see the red parts
FRIDGE_TEMPS = {1: 4.0, 2: 4.5, 3: 3.5}

# The app saves one reading a minute, so the fake ones do too
MINUTES = DAYS * 24 * 60


# One fridge's readings, from DAYS ago up to now.
# `taken` is the minutes that already have a real reading, like "2026-11-21 14:05". Those are skipped
def make_readings(fridge_id, normal_temp, taken):
    readings = []
    now = datetime.now()
    door_open = 0      # how much warmer the fridge is right now because the door was opened
    humidity = 50.0

    for minute in range(MINUTES, 0, -1):
        time = now - timedelta(minutes=minute)

        # The compressor turns on and off about every 40 minutes, so the temperature goes up and down a little
        compressor = 0.4 * math.sin(minute / 40 * 2 * math.pi)

        # Busier in the day (8:00 to 20:00), so the door is opened more often
        busy = 8 <= time.hour < 20
        if random.random() < (0.02 if busy else 0.003):
            door_open += random.uniform(1.0, 3.0)
        door_open *= 0.9   # the fridge cools back down over a few minutes

        # About once a day the fridge gets too warm for an hour, like a door left open
        if random.random() < 1 / (24 * 60):
            door_open += 6

        temperature = normal_temp + compressor + door_open + random.uniform(-0.15, 0.15)

        # Humidity goes up when the door is open and drifts slowly the rest of the time
        humidity += random.uniform(-0.5, 0.5) + door_open * 0.3
        humidity = min(max(humidity, 35), 85)
        humidity += (50 - humidity) * 0.02   # slowly back towards 50 %

        if time.strftime("%Y-%m-%d %H:%M") in taken:
            continue
        readings.append((fridge_id, round(temperature, 1), round(humidity, 1), time.strftime(DATE_FORMAT)))
    return readings


# Option 2: add DAYS days of made-up readings to the fridge charts, keeping everything else.
# It saves a copy of the database first (store-backup.db). To undo, stop the app and copy it back over store.db
def fill_history():
    answer = input(f"Add {DAYS} days of fake readings to fridges {list(FRIDGE_TEMPS)}? (y/n) ")
    if answer.strip().lower() != "y":
        print("Nothing changed")
    else:
        # Only the first time, so the copy is always from before any fake readings
        backup = DB_PATH.replace("store.db", "store-backup.db")
        if not os.path.exists(backup):
            shutil.copy(DB_PATH, backup)
            print(f"Saved a copy of the database to {backup}")

        conn = connect()
        try:
            for fridge_id, normal_temp in FRIDGE_TEMPS.items():
                # The minutes this fridge already has a real reading for ("2026-11-21 14:05")
                rows = conn.execute("SELECT substr(recordedAt, 1, 16) FROM Reading WHERE fridgeID = ?", (fridge_id,))
                taken = {row[0] for row in rows}
                readings = make_readings(fridge_id, normal_temp, taken)
                conn.executemany(
                    "INSERT INTO Reading (fridgeID, temperature, humidity, recordedAt) VALUES (?, ?, ?, ?)",
                    readings,
                )
                print(f"Fridge {fridge_id}: added {len(readings)} readings")
            conn.commit()
        finally:
            conn.close()
        print("Done. Reload the fridge pages to see the charts")


# How many days of sales to make (option 3)
SALES_DAYS = 30

# Every fridge gets this limit (°C). The fridges sit around 4 °C, so only the "door left open" times go over it
FRIDGE_LIMIT = 6.0

CATEGORIES = ["Drinks", "Dairy", "Ready to eat", "Snacks", "Fruit"]

# name, category, producer, price, cost, low stock at, taxable, how popular (higher sells more),
# days between deliveries, units per delivery.
# Milk, eggs, fruit, juice and water have no sales tax in Quebec. Soft drinks, snacks and ready meals do
PRODUCTS = [
    ("Coca-Cola 355 mL", "Drinks", "Coca-Cola", "1.79", "0.85", 6, True, 10, 7, 36),
    ("Sprite 355 mL", "Drinks", "Coca-Cola", "1.79", "0.85", 6, True, 6, 7, 24),
    ("Red Bull 250 mL", "Drinks", "Red Bull", "3.49", "2.00", 4, True, 4, 7, 16),
    ("Eska Spring Water 500 mL", "Drinks", "Eska", "1.49", "0.45", 6, False, 8, 7, 30),
    ("Oasis Orange Juice 960 mL", "Drinks", "Lassonde", "4.29", "2.60", 3, False, 4, 7, 14),
    ("Natrel 2% Milk 1 L", "Dairy", "Natrel", "3.49", "2.30", 4, False, 7, 4, 16),
    ("Liberté Greek Yogurt 750 g", "Dairy", "Liberté", "5.99", "3.60", 3, False, 3, 7, 10),
    ("Black Diamond Cheddar 400 g", "Dairy", "Saputo", "7.49", "4.80", 2, False, 2, 10, 8),
    ("Burnbrae Large Eggs 12", "Dairy", "Burnbrae Farms", "4.79", "3.10", 3, False, 4, 7, 12),
    ("Ham and Cheese Sandwich", "Ready to eat", "Vanier Kitchen", "6.49", "3.20", 3, True, 6, 3, 10),
    ("Chicken Caesar Wrap", "Ready to eat", "Vanier Kitchen", "7.49", "3.80", 3, True, 4, 3, 8),
    ("Garden Salad", "Ready to eat", "Vanier Kitchen", "5.99", "2.90", 2, True, 3, 3, 6),
    ("Lay's Classic Chips 235 g", "Snacks", "Frito-Lay", "4.49", "2.40", 4, True, 5, 10, 18),
    ("Kit Kat Bar", "Snacks", "Nestlé", "1.99", "0.90", 6, True, 6, 10, 30),
    ("McIntosh Apple", "Fruit", "Vergers Lafrance", "0.99", "0.40", 6, False, 5, 7, 24),
]

PAYMENT_METHODS = ["card", "card", "card", "mobile", "cash"]


# A 12 digit UPC with the right check digit at the end, like a real barcode
def make_upc(number):
    digits = f"06{number:09d}"
    odd = sum(int(d) for d in digits[0::2])
    even = sum(int(d) for d in digits[1::2])
    check = (10 - (odd * 3 + even) % 10) % 10
    return digits + str(check)


# How many shoppers in this hour (more at lunch and after school, fewer on weekends)
def shoppers_in_hour(day, hour):
    if hour < 8 or hour >= 21:
        return 0
    busy = 1.0
    if 11 <= hour < 14 or 16 <= hour < 18:
        busy = 2.0
    if day.weekday() >= 5:
        busy *= 0.5
    return sum(1 for _ in range(3) if random.random() < 0.3 * busy)


# Option 3: start over with a new database full of demo data that makes sense together:
# products, deliveries, 30 days of sales and 7 days of fridge readings.
# The customer accounts (and their passwords) are kept, so you can still sign in. Stop the app first.
# The old database is saved first as store-backup-<date>.db. To undo, copy it back over store.db
def fresh_database():
    answer = input("This replaces store.db with demo data. Customer accounts are kept. Continue? (y/n) ")
    if answer.strip().lower() != "y":
        print("Nothing changed")
        return

    now = datetime.now()

    # 1. Save the old database and keep its customer accounts
    customers = []
    if os.path.exists(DB_PATH):
        backup = DB_PATH.replace("store.db", f"store-backup-{now:%Y%m%d-%H%M%S}.db")
        shutil.copy(DB_PATH, backup)
        print(f"Saved the old database to {backup}")

        old = sqlite3.connect(DB_PATH)
        customers = old.execute(
            "SELECT customerID, customerName, address, phoneNumber, email, passwordHash, role, membershipNumber, createdAt FROM Customer"
        ).fetchall()
        old.close()
        os.remove(DB_PATH)

    # 2. A new empty database with all the tables
    init_database.main()

    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        # 3. The customer accounts, with 0 points (the demo sales below give them points)
        for customer in customers:
            conn.execute(
                """INSERT INTO Customer (customerID, customerName, address, phoneNumber, email, passwordHash, role, membershipNumber, createdAt)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                customer,
            )
        customer_ids = [customer[0] for customer in customers]
        print(f"Kept {len(customers)} customer accounts")

        # 4. Categories, producers and products
        category_ids = {}
        for name in CATEGORIES:
            category_ids[name] = conn.execute("INSERT INTO Category (categoryName) VALUES (?)", (name,)).lastrowid

        producer_ids = {}
        for product in PRODUCTS:
            producer = product[2]
            if producer not in producer_ids:
                producer_ids[producer] = conn.execute("INSERT INTO Producer (producerName) VALUES (?)", (producer,)).lastrowid

        products = []
        for number, (name, category, producer, price, cost, low, taxable, popular, every, quantity) in enumerate(PRODUCTS, start=1):
            product_id = conn.execute(
                """INSERT INTO Product (productName, categoryID, producerID, price, costPrice, upc, lowStockThreshold, isTaxable, createdAt)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (name, category_ids[category], producer_ids[producer], price, cost, make_upc(number), low, taxable,
                 (now - timedelta(days=SALES_DAYS + 5)).strftime(DATE_FORMAT)),
            ).lastrowid
            products.append({"id": product_id, "price": Decimal(price), "cost": cost, "taxable": taxable,
                             "popular": popular, "every": every, "quantity": quantity, "shelf": []})
        print(f"Added {len(products)} products")

        # 5. Go through the last SALES_DAYS days one hour at a time: deliveries in the morning, then shoppers.
        # Each unit gets a made-up EPC (real tags are added with Receive stock in the app)
        epc_count = 0
        sales = 0
        start = (now - timedelta(days=SALES_DAYS)).replace(hour=0, minute=0, second=0, microsecond=0)
        for day_number in range(SALES_DAYS + 1):
            day = start + timedelta(days=day_number)

            # Deliveries. Each product comes every few days, and the first one stocks the shelf
            for product in products:
                if day_number % product["every"] == 0:
                    reception_id = conn.execute(
                        "INSERT INTO Reception (productID, quantityReceived, dateReceived) VALUES (?, ?, ?)",
                        (product["id"], product["quantity"], day.strftime("%Y-%m-%d")),
                    ).lastrowid
                    for _ in range(product["quantity"]):
                        epc_count += 1
                        epc = f"DE30{epc_count:020X}"   # 24 hex characters
                        conn.execute(
                            "INSERT INTO ProductItem (epc, productID, receptionID, status) VALUES (?, ?, ?, 'in_stock')",
                            (epc, product["id"], reception_id),
                        )
                        product["shelf"].append(epc)

            for hour in range(24):
                for _ in range(shoppers_in_hour(day, hour)):
                    moment = day.replace(hour=hour, minute=random.randint(0, 59), second=random.randint(0, 59))
                    if moment > now:
                        continue

                    # 1 to 4 different products, the popular ones more often. Only what is on the shelf
                    on_shelf = [p for p in products if p["shelf"]]
                    if not on_shelf:
                        continue
                    basket = []
                    for _ in range(random.randint(1, 4)):
                        product = random.choices(on_shelf, weights=[p["popular"] for p in on_shelf])[0]
                        if product not in basket:
                            basket.append(product)

                    # Same math as a real checkout (models/checkout.py)
                    lines = []
                    for product in basket:
                        quantity = min(random.choice([1, 1, 1, 2]), len(product["shelf"]))
                        lines.append((product, quantity))
                    subtotal = sum((p["price"] * q for p, q in lines), Decimal("0"))
                    taxable_subtotal = sum((p["price"] * q for p, q in lines if p["taxable"]), Decimal("0"))
                    gst = tax_for(taxable_subtotal, GST_RATE)
                    qst = tax_for(taxable_subtotal, QST_RATE)
                    points = int(subtotal // POINTS_STEP) * POINTS_PER_STEP
                    customer_id = random.choice(customer_ids) if customer_ids else None

                    purchase_id = conn.execute(
                        """INSERT INTO Purchase (customerID, purchaseDate, subtotal, gstAmount, qstAmount, taxAmount, total, pointsEarned, paymentMethod)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (customer_id, moment.strftime(DATE_FORMAT), str(subtotal), str(gst), str(qst), str(gst + qst),
                         str(subtotal + gst + qst), points, random.choice(PAYMENT_METHODS)),
                    ).lastrowid
                    if customer_id is not None:
                        conn.execute("UPDATE Customer SET totalPoints = totalPoints + ? WHERE customerID = ?", (points, customer_id))

                    for product, quantity in lines:
                        line_id = conn.execute(
                            "INSERT INTO PurchaseItem (purchaseID, productID, quantity, unitPrice, unitCost, isTaxable) VALUES (?, ?, ?, ?, ?, ?)",
                            (purchase_id, product["id"], quantity, str(product["price"]), product["cost"], product["taxable"]),
                        ).lastrowid
                        for _ in range(quantity):
                            epc = product["shelf"].pop(0)   # the oldest unit sells first
                            conn.execute("UPDATE ProductItem SET status = 'sold', purchaseItemID = ? WHERE epc = ?", (line_id, epc))
                    sales += 1
        print(f"Added {sales} sales and {epc_count} units over {SALES_DAYS} days")

        # 6. Fridges: the same limit for all, then 7 days of readings
        conn.execute("UPDATE Fridge SET temp_threshold = ?", (FRIDGE_LIMIT,))
        fridge_ids = [row[0] for row in conn.execute("SELECT fridgeID FROM Fridge ORDER BY fridgeID")]
        for fridge_id in fridge_ids:
            readings = make_readings(fridge_id, FRIDGE_TEMPS.get(fridge_id, 4.0), set())
            conn.executemany(
                "INSERT INTO Reading (fridgeID, temperature, humidity, recordedAt) VALUES (?, ?, ?, ?)",
                readings,
            )

            # The MSP01 is in this fridge: it also saves light and motion. The light comes on and
            # someone is moving in front of it when the door opens (the temperature jumps up)
            if MSP01_ENABLED and fridge_id == MSP01_FRIDGE_ID:
                previous = None
                for _, temperature, humidity, recorded_at in readings:
                    door_opened = previous is not None and temperature - previous > 0.8
                    light = random.randint(150, 300) if door_opened else random.randint(0, 5)
                    conn.execute(
                        "INSERT INTO RoomReading (temperature, humidity, light, recordedAt) VALUES (?, ?, ?, ?)",
                        (temperature, humidity, light, recorded_at),
                    )
                    if door_opened:
                        conn.execute("INSERT INTO MotionEvent (detectedAt) VALUES (?)", (recorded_at,))
                    previous = temperature
        print(f"Added 7 days of readings to fridges {fridge_ids}, limit {FRIDGE_LIMIT} °C")

        conn.commit()
    finally:
        conn.close()
    print("Done. Start the app and sign in with your usual account")


# Option 1: pretend to be the ESP32s and the MSP01 and send a reading every few seconds over MQTT.
# Set MQTT_BROKER = "localhost", FRIDGES_ENABLED = True and MSP01_ENABLED = True in config.py first
def fake_sensors():
    temperatures = dict(START_TEMPS)
    msp01_temperature = MSP01_START_TEMP

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    if MQTT_USERNAME:
        client.username_pw_set(MQTT_USERNAME, MQTT_PASSWORD)
    client.connect(MQTT_BROKER, MQTT_PORT, 60)
    client.loop_start()
    print(f"Sending fake readings to {MQTT_BROKER} every {SEND_EVERY} s. Ctrl+C to stop.")

    try:
        while True:
            for fridge_id in temperatures:
                # Drift the temperature up or down a little, like a real fridge
                temperatures[fridge_id] += random.uniform(-0.5, 0.5)
                temperature = round(temperatures[fridge_id], 1)
                humidity = random.randint(40, 60)

                client.publish(f"frig{fridge_id}/temperature", temperature)
                client.publish(f"frig{fridge_id}/humidity", humidity)
                print(f"Frig{fridge_id}: {temperature} C, {humidity} %")

            # The MSP01 sensor, like "msp01/temperature" -> "5.2"
            msp01_temperature += random.uniform(-0.5, 0.5)
            temperature = round(msp01_temperature, 1)
            humidity = random.randint(40, 60)
            light = random.randint(0, 300)
            # Someone walks past about one time in five
            motion = 1 if random.random() < 0.2 else 0
            client.publish(f"{MSP01_TOPIC}/temperature", temperature)
            client.publish(f"{MSP01_TOPIC}/humidity", humidity)
            client.publish(f"{MSP01_TOPIC}/light", light)
            client.publish(f"{MSP01_TOPIC}/bright", 1 if light > 50 else 0)
            client.publish(f"{MSP01_TOPIC}/motion", motion)
            client.publish(f"{MSP01_TOPIC}/battery", 90)
            client.publish(f"{MSP01_TOPIC}/rssi", random.randint(-80, -50))
            print(f"MSP01: {temperature} C, {humidity} %, light {light}, motion {motion}")

            time.sleep(SEND_EVERY)
    except KeyboardInterrupt:
        print("Stopped")
    finally:
        client.loop_stop()
        client.disconnect()


def main():
    print("1. Send fake sensor readings over MQTT")
    print("2. Add 7 days of fake readings to the fridge charts")
    print("3. Replace the database with demo data")
    choice = input("Which one? (1, 2 or 3) ").strip()
    if choice == "1":
        fake_sensors()
    elif choice == "2":
        fill_history()
    elif choice == "3":
        fresh_database()
    else:
        print("Nothing changed")


if __name__ == "__main__":
    main()
