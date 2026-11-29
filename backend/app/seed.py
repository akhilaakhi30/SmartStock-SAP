"""Seed a small deterministic demo dataset when the database is empty."""
from datetime import date, timedelta
from .database import Base, SessionLocal, engine
from .models import InventoryBalance, Location, Product, Requisition, Sale, Supplier

def initialize():
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        for code, name, address in [("WH-NORTH", "North Distribution Center", "North campus"), ("WH-CENTRAL", "Central Warehouse", "Main campus"), ("WH-SOUTH", "South Fulfillment Hub", "South campus")]:
            if not db.query(Location).filter_by(code=code).first(): db.add(Location(code=code, name=name, address=address))
        db.commit()
        if db.query(Product).count():
            location = db.query(Location).filter_by(code="WH-CENTRAL").one()
            for p in db.query(Product).all():
                if not db.query(InventoryBalance).filter_by(product_id=p.id).first():
                    db.add(InventoryBalance(product_id=p.id, location_id=location.id, physical_stock=p.stock, reserved_stock=0))
            db.commit()
            return
        suppliers = [
            Supplier(name="ByteWave IT Supply", contact="Demo Contact", email="orders@bytewave.example", lead_time_days=8),
            Supplier(name="OfficePrime Distribution", contact="Demo Contact", email="sales@officeprime.example", lead_time_days=5),
            Supplier(name="PackRight Materials", contact="Demo Contact", email="supply@packright.example", lead_time_days=9),
            Supplier(name="SafeWorks Industrial", contact="Demo Contact", email="orders@safeworks.example", lead_time_days=7),
        ]
        db.add_all(suppliers); db.flush()
        rows = [
            ("IT-5001", "USB-C Docking Station", "IT Equipment", 18, 10, 50, 6799, 0, 8, 1),
            ("IT-5002", "65W Laptop Adapter", "IT Equipment", 9, 12, 45, 2499, 0, 8, 2),
            ("IT-5003", "HDMI Cable - 2m", "Accessories", 0, 15, 80, 499, 0, 8, 4),
            ("IT-5004", "16GB DDR4 Memory Module", "IT Equipment", 32, 12, 60, 3299, 0, 8, 2),
            ("OFF-2101", "A4 Copy Paper - Box", "Office", 45, 30, 120, 1250, 1, 5, 3),
            ("OFF-2102", "Laser Toner Cartridge - Black", "Office", 8, 12, 40, 5499, 1, 5, 1),
            ("PKG-3101", "Shipping Carton - Medium", "Packaging", 135, 50, 240, 42, 2, 9, 6),
            ("PKG-3102", "Bubble Mailer Pack - 50", "Packaging", 26, 30, 100, 680, 2, 9, 3),
            ("SAFE-4101", "Cut-Resistant Gloves - Pair", "Safety", 62, 25, 120, 210, 3, 7, 3),
            ("SAFE-4102", "Protective Safety Glasses", "Safety", 21, 20, 80, 325, 3, 7, 1),
        ]
        products = [Product(product_code=c, name=n, category=cat, stock=s, min_stock=mi, max_stock=ma, unit_price=p, supplier_id=suppliers[si].id, lead_time_days=lt) for c,n,cat,s,mi,ma,p,si,lt,_ in rows]
        db.add_all(products); db.flush()
        location = db.query(Location).filter_by(code="WH-CENTRAL").one()
        for p in products: db.add(InventoryBalance(product_id=p.id, location_id=location.id, physical_stock=p.stock, reserved_stock=0))
        for product, row in zip(products, rows):
            daily = row[9]
            for day in range(1, 91):
                # Vary sales lightly while keeping an explainable positive daily demand.
                qty = max(0, daily + ((day * (product.id + 2)) % 5 - 2))
                db.add(Sale(product_id=product.id, sold_on=date.today()-timedelta(days=91-day), quantity=qty))
        db.commit()
    finally:
        db.close()
