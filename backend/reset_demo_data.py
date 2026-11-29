"""Explicitly replace the local demo catalog and its dependent sample data.

Run from the backend directory with:
    python reset_demo_data.py
This deletes local requisitions, sales history, chat sessions, products and
suppliers before inserting the replacement demo catalog from app.seed.
"""
from app.database import SessionLocal
from app.models import ChatMessage, ChatSession, Product, Requisition, Sale, Supplier
from app.seed import initialize

def reset():
    db = SessionLocal()
    try:
        for model in (ChatMessage, ChatSession, Requisition, Sale, Product, Supplier):
            db.query(model).delete(synchronize_session=False)
        db.commit()
    finally:
        db.close()
    initialize()

if __name__ == "__main__":
    reset()
    print("Replaced local demo data with 10 products and 4 suppliers.")
