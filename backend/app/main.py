from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
import json
import os
import pandas as pd
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session
from sqlalchemy import func, update
from .database import get_db
from .models import ChatMessage, ChatSession, CustomerOrder, IncomingPurchaseOrder, InventoryAlert, InventoryBalance, Location, Product, Requisition, Sale, StockMovement, StockTransfer, Supplier
from .inventory_service import expire_reservations, release_order, reserve_order
from .planning import calculate_plan
from .schemas import ChatMessageIn, ProductIn, RequisitionIn, StatusIn, SupplierIn
from .seed import initialize

load_dotenv()
app = FastAPI(title="SmartStock SAP Training Prototype", version="1.0.0", description="Local inventory planning demo; not connected to SAP.")
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"], allow_methods=["*"], allow_headers=["*"])
@app.on_event("startup")
def startup(): initialize()

class InventoryEvents:
    def __init__(self): self.clients = set()
    async def publish(self, event):
        gone=[]
        for client in self.clients:
            try: await client.send_json(event)
            except Exception: gone.append(client)
        for client in gone: self.clients.discard(client)
events = InventoryEvents()

@app.websocket("/ws/inventory")
async def inventory_socket(socket: WebSocket):
    await socket.accept(); events.clients.add(socket)
    try:
        while True: await socket.receive_text()
    except WebSocketDisconnect: events.clients.discard(socket)

def forecast(db: Session, product: Product):
    sales = db.query(Sale).filter(Sale.product_id == product.id, Sale.sold_on >= date.today()-timedelta(days=90)).all()
    avg = float(pd.DataFrame([{"quantity": x.quantity} for x in sales])["quantity"].mean()) if sales else 0.0
    return calculate_plan(avg, product.lead_time_days, product.stock, product.max_stock)

def product_payload(db, p):
    f = forecast(db, p)
    balances=db.query(InventoryBalance).filter_by(product_id=p.id).all()
    physical=sum(b.physical_stock for b in balances) if balances else p.stock
    reserved=sum(b.reserved_stock for b in balances)
    incoming=db.query(func.sum(IncomingPurchaseOrder.quantity)).filter(IncomingPurchaseOrder.product_id==p.id,IncomingPurchaseOrder.status.in_(["Open","Delayed"])).scalar() or 0
    available=physical-reserved
    position=available+incoming
    state = "Out of stock" if available == 0 else "Low stock" if position <= max(p.min_stock, f["reorder_point"]) else "Healthy"
    target=min(p.max_stock, max(f["reorder_point"], round(f["average_daily_demand"]*30+f["safety_stock"])))
    suggestion=max(0,target-position) if position<=max(p.min_stock,f["reorder_point"]) else 0
    return {"id":p.id,"product_code":p.product_code,"name":p.name,"category":p.category,"stock":physical,"physical_stock":physical,"reserved_stock":reserved,"available_stock":available,"incoming_stock":incoming,"inventory_position":position,"min_stock":p.min_stock,"max_stock":p.max_stock,"unit_price":p.unit_price,"supplier_id":p.supplier_id,"supplier_name":p.supplier.name if p.supplier else "Unassigned","lead_time_days":p.lead_time_days,"status":state,**f,"suggested_quantity":suggestion}

@app.get("/api/health")
def health(): return {"status":"ok","sap_connected":False}

@app.get("/api/locations")
def list_locations(db:Session=Depends(get_db)):
    return [{"id":l.id,"code":l.code,"name":l.name,"address":l.address} for l in db.query(Location).order_by(Location.code).all()]

@app.get("/api/locations/{location_id}/inventory")
def location_inventory(location_id:int,db:Session=Depends(get_db)):
    location=db.get(Location,location_id)
    if not location: raise HTTPException(404,"Location not found")
    return {"location":{"id":location.id,"code":location.code,"name":location.name},"items":[{"product_id":b.product_id,"product_code":b.product.product_code,"name":b.product.name,"physical_stock":b.physical_stock,"reserved_stock":b.reserved_stock,"available_stock":b.physical_stock-b.reserved_stock} for b in db.query(InventoryBalance).filter_by(location_id=location_id).all()]}

@app.get("/api/orders")
def list_orders(db:Session=Depends(get_db)):
    expire_reservations(db)
    return [{"id":o.id,"idempotency_key":o.idempotency_key,"product_id":o.product_id,"product_code":db.get(Product,o.product_id).product_code,"product_name":db.get(Product,o.product_id).name,"quantity":o.quantity,"location_id":o.location_id,"location":db.get(Location,o.location_id).name if o.location_id else None,"status":o.status,"expires_at":o.expires_at.isoformat() if o.expires_at else None} for o in db.query(CustomerOrder).order_by(CustomerOrder.id.desc()).all()]

@app.post("/api/orders")
async def create_order(body:dict,db:Session=Depends(get_db)):
    try:
        product_id=int(body.get("product_id")); quantity=int(body.get("quantity")); key=str(body.get("idempotency_key") or "").strip(); location_id=int(body["location_id"]) if body.get("location_id") else None
    except (TypeError,ValueError): raise HTTPException(422,"product_id, positive quantity, and idempotency_key are required")
    if quantity<=0 or not key or len(key)>120: raise HTTPException(422,"Provide a positive quantity and idempotency_key (1-120 characters)")
    if not db.get(Product,product_id): raise HTTPException(404,"Product not found")
    if location_id and not db.get(Location,location_id): raise HTTPException(404,"Location not found")
    expire_reservations(db)
    try: order=reserve_order(db,product_id,quantity,key,location_id)
    except ValueError as e: raise HTTPException(409,str(e))
    await events.publish({"type":"inventory.changed","product_id":product_id,"reason":"reservation"})
    return {"id":order.id,"product_id":order.product_id,"quantity":order.quantity,"location_id":order.location_id,"status":order.status,"expires_at":order.expires_at.isoformat() if order.expires_at else None,"message":"Stock reserved for 15 minutes." if order.status=="Reserved" else "Order rejected: no matching location has enough available stock."}

@app.patch("/api/orders/{order_id}")
async def update_order(order_id:int,body:dict,db:Session=Depends(get_db)):
    order=db.get(CustomerOrder,order_id)
    if not order: raise HTTPException(404,"Order not found")
    status=body.get("status")
    allowed={"Reserved":{"Confirmed","Cancelled"},"Confirmed":{"Cancelled","Fulfilled"}}
    if status not in allowed.get(order.status,set()): raise HTTPException(409,f"Cannot change {order.status} order to {status}")
    release_order(db,order,status)
    await events.publish({"type":"inventory.changed","product_id":order.product_id,"reason":"order_status"})
    return {"id":order.id,"status":order.status}

@app.get("/api/stock-movements")
def stock_movements(db:Session=Depends(get_db),limit:int=Query(default=200,ge=1,le=1000)):
    return [{"id":m.id,"product_id":m.product_id,"product_code":db.get(Product,m.product_id).product_code,"product_name":db.get(Product,m.product_id).name,"location_id":m.location_id,"location":db.get(Location,m.location_id).name if m.location_id else None,"type":m.movement_type,"quantity":m.quantity,"reference":m.reference,"created_at":m.created_at.isoformat()} for m in db.query(StockMovement).order_by(StockMovement.id.desc()).limit(limit).all()]

@app.get("/api/purchase-orders")
def purchase_orders(db:Session=Depends(get_db)):
    return [{"id":po.id,"product_id":po.product_id,"product_code":db.get(Product,po.product_id).product_code,"product_name":db.get(Product,po.product_id).name,"location_id":po.location_id,"location":db.get(Location,po.location_id).name,"quantity":po.quantity,"status":po.status,"expected_on":po.expected_on.isoformat() if po.expected_on else None} for po in db.query(IncomingPurchaseOrder).order_by(IncomingPurchaseOrder.id.desc()).all()]

@app.post("/api/purchase-orders")
async def add_purchase_order(body:dict,db:Session=Depends(get_db)):
    try: product_id=int(body["product_id"]); quantity=int(body["quantity"]); location_id=int(body["location_id"])
    except (KeyError,TypeError,ValueError): raise HTTPException(422,"product_id, location_id and positive quantity are required")
    if quantity<=0: raise HTTPException(422,"Quantity must be positive")
    p=db.get(Product,product_id); location=db.get(Location,location_id)
    if not p or not location: raise HTTPException(404,"Product or location not found")
    po=IncomingPurchaseOrder(product_id=product_id,location_id=location_id,quantity=quantity,status="Open")
    db.add(po);db.commit();db.refresh(po)
    await events.publish({"type":"inventory.changed","product_id":product_id,"reason":"incoming_purchase_order"})
    return {"id":po.id,"status":po.status,"quantity":po.quantity}

@app.patch("/api/purchase-orders/{po_id}")
async def update_purchase_order(po_id:int,body:dict,db:Session=Depends(get_db)):
    po=db.get(IncomingPurchaseOrder,po_id)
    if not po: raise HTTPException(404,"Purchase order not found")
    status=body.get("status")
    if po.status not in {"Open","Delayed"} or status not in {"Delayed","Cancelled","Received"}: raise HTTPException(409,"Invalid purchase order status transition")
    if status=="Received":
        balance=db.query(InventoryBalance).filter_by(product_id=po.product_id,location_id=po.location_id).first()
        if not balance: balance=InventoryBalance(product_id=po.product_id,location_id=po.location_id,physical_stock=0,reserved_stock=0);db.add(balance)
        balance.physical_stock+=po.quantity;db.get(Product,po.product_id).stock+=po.quantity
        db.add(StockMovement(product_id=po.product_id,location_id=po.location_id,movement_type="GoodsReceipt",quantity=po.quantity,reference=f"PO {po.id}"))
    po.status=status;db.commit()
    await events.publish({"type":"inventory.changed","product_id":po.product_id,"reason":"purchase_order_status"})
    return {"id":po.id,"status":po.status}

@app.get("/api/transfers")
def transfers(db:Session=Depends(get_db)):
    return [{"id":t.id,"product_id":t.product_id,"product_code":db.get(Product,t.product_id).product_code,"product_name":db.get(Product,t.product_id).name,"source_location_id":t.source_location_id,"source":db.get(Location,t.source_location_id).name,"destination_location_id":t.destination_location_id,"destination":db.get(Location,t.destination_location_id).name,"quantity":t.quantity,"status":t.status} for t in db.query(StockTransfer).order_by(StockTransfer.id.desc()).all()]

@app.post("/api/transfers")
async def create_transfer(body:dict,db:Session=Depends(get_db)):
    try: product_id=int(body["product_id"]);quantity=int(body["quantity"]);source_id=int(body["source_location_id"]);dest_id=int(body["destination_location_id"])
    except (KeyError,TypeError,ValueError): raise HTTPException(422,"Provide product, source, destination and quantity")
    if quantity<=0 or source_id==dest_id: raise HTTPException(422,"Quantity must be positive and locations must differ")
    source=db.query(InventoryBalance).filter_by(product_id=product_id,location_id=source_id).first()
    if not source: raise HTTPException(409,"Insufficient available stock at source")
    if not db.get(Location,dest_id): raise HTTPException(404,"Destination location not found")
    reserved=db.execute(update(InventoryBalance).where(InventoryBalance.id==source.id,InventoryBalance.physical_stock-InventoryBalance.reserved_stock>=quantity).values(reserved_stock=InventoryBalance.reserved_stock+quantity))
    if reserved.rowcount!=1: db.rollback();raise HTTPException(409,"Insufficient available stock at source")
    t=StockTransfer(product_id=product_id,source_location_id=source_id,destination_location_id=dest_id,quantity=quantity,status="Pending")
    db.add(t);db.flush();db.add(StockMovement(product_id=product_id,location_id=source_id,movement_type="TransferReserve",quantity=quantity,reference=f"Transfer {t.id}"));db.commit()
    await events.publish({"type":"inventory.changed","product_id":product_id,"reason":"transfer_created"})
    return {"id":t.id,"status":t.status,"quantity":quantity}

@app.patch("/api/transfers/{transfer_id}")
async def update_transfer(transfer_id:int,body:dict,db:Session=Depends(get_db)):
    t=db.get(StockTransfer,transfer_id)
    if not t: raise HTTPException(404,"Transfer not found")
    status=body.get("status")
    if t.status!="Pending" or status not in {"Received","Cancelled"}: raise HTTPException(409,"Only pending transfers can be received or cancelled")
    source=db.query(InventoryBalance).filter_by(product_id=t.product_id,location_id=t.source_location_id).one()
    if status=="Received":
        dest=db.query(InventoryBalance).filter_by(product_id=t.product_id,location_id=t.destination_location_id).first()
        if not dest: dest=InventoryBalance(product_id=t.product_id,location_id=t.destination_location_id,physical_stock=0,reserved_stock=0);db.add(dest)
        source.physical_stock-=t.quantity;source.reserved_stock-=t.quantity;dest.physical_stock+=t.quantity
        db.add(StockMovement(product_id=t.product_id,location_id=t.source_location_id,movement_type="TransferOut",quantity=t.quantity,reference=f"Transfer {t.id}"))
        db.add(StockMovement(product_id=t.product_id,location_id=t.destination_location_id,movement_type="TransferIn",quantity=t.quantity,reference=f"Transfer {t.id}"))
    else: source.reserved_stock-=t.quantity
    t.status=status;db.commit()
    await events.publish({"type":"inventory.changed","product_id":t.product_id,"reason":"transfer_status"})
    return {"id":t.id,"status":t.status}

@app.get("/api/alerts")
def alerts(db:Session=Depends(get_db)):
    rows=[]
    for p in db.query(Product).all():
        payload=product_payload(db,p)
        if payload["status"]!="Healthy": rows.append({"id":f"stock-{p.id}","kind":payload["status"],"product_id":p.id,"product_code":p.product_code,"product_name":p.name,"message":f"{payload['available_stock']} available; reorder point {payload['reorder_point']}.","severity":"critical" if payload["status"]=="Out of stock" else "warning"})
    rows += [{"id":f"alert-{a.id}","kind":a.kind,"product_id":a.product_id,"message":a.message,"severity":"warning"} for a in db.query(InventoryAlert).filter_by(status="Open").all()]
    return rows
@app.get("/api/products")
def list_products(db: Session=Depends(get_db), search: str=Query(default=""), category: str=Query(default="")):
    q=db.query(Product)
    if search: q=q.filter((Product.name.ilike(f"%{search}%")) | (Product.product_code.ilike(f"%{search}%")))
    if category: q=q.filter(Product.category==category)
    return [product_payload(db,p) for p in q.order_by(Product.product_code).all()]
@app.post("/api/products")
def create_product(body: ProductIn, db: Session=Depends(get_db)):
    if body.max_stock < body.min_stock: raise HTTPException(422,"Maximum stock must be at least minimum stock")
    if db.query(Product).filter_by(product_code=body.product_code).first(): raise HTTPException(409,"Product ID already exists")
    p=Product(**body.model_dump()); db.add(p); db.flush()
    location=db.query(Location).filter_by(code="WH-CENTRAL").first()
    if location: db.add(InventoryBalance(product_id=p.id,location_id=location.id,physical_stock=p.stock,reserved_stock=0))
    db.commit(); db.refresh(p); return product_payload(db,p)
@app.put("/api/products/{product_id}")
def update_product(product_id:int, body:ProductIn, db:Session=Depends(get_db)):
    p=db.get(Product,product_id)
    if not p: raise HTTPException(404,"Product not found")
    if body.max_stock<body.min_stock: raise HTTPException(422,"Maximum stock must be at least minimum stock")
    duplicate=db.query(Product).filter(Product.product_code==body.product_code,Product.id!=product_id).first()
    if duplicate: raise HTTPException(409,"Product ID already exists")
    values=body.model_dump()
    old_stock=sum(b.physical_stock for b in db.query(InventoryBalance).filter_by(product_id=p.id).all())
    if values["stock"] != old_stock:
        balances=db.query(InventoryBalance).filter_by(product_id=p.id).order_by(InventoryBalance.location_id).all()
        delta=values["stock"]-old_stock
        if delta<0:
            available=old_stock-sum(b.reserved_stock for b in balances)
            if -delta>available: raise HTTPException(409,"Stock cannot be reduced below currently reserved quantity")
            for b in reversed(balances):
                take=min(b.physical_stock-b.reserved_stock,-delta);b.physical_stock-=take;delta+=take
                if delta==0: break
        elif balances: balances[0].physical_stock+=delta
        else:
            location=db.query(Location).filter_by(code="WH-CENTRAL").first()
            if location: db.add(InventoryBalance(product_id=p.id,location_id=location.id,physical_stock=values["stock"],reserved_stock=0))
    for k,v in values.items():
        if k!="stock": setattr(p,k,v)
    p.stock=values["stock"]
    db.commit(); db.refresh(p); return product_payload(db,p)
@app.delete("/api/products/{product_id}")
def delete_product(product_id:int, db:Session=Depends(get_db)):
    p=db.get(Product,product_id)
    if not p: raise HTTPException(404,"Product not found")
    if db.query(Requisition).filter_by(product_id=product_id).first(): raise HTTPException(409,"Product has requisitions; retain it for audit history")
    if db.query(CustomerOrder).filter_by(product_id=product_id).first() or db.query(StockTransfer).filter_by(product_id=product_id).first() or db.query(StockMovement).filter_by(product_id=product_id).first(): raise HTTPException(409,"Product has inventory history; retain it for audit history")
    db.query(InventoryBalance).filter_by(product_id=product_id).delete()
    db.query(Sale).filter_by(product_id=product_id).delete(); db.delete(p); db.commit(); return {"deleted":True}
@app.get("/api/suppliers")
def suppliers(db:Session=Depends(get_db)):
    return [{"id":s.id,"name":s.name,"contact":s.contact,"email":s.email,"lead_time_days":s.lead_time_days,"product_count":db.query(Product).filter_by(supplier_id=s.id).count()} for s in db.query(Supplier).all()]
@app.post("/api/suppliers")
def add_supplier(body:SupplierIn,db:Session=Depends(get_db)):
    if db.query(Supplier).filter_by(name=body.name).first(): raise HTTPException(409,"Supplier already exists")
    s=Supplier(**body.model_dump());db.add(s);db.commit();db.refresh(s);return s
@app.get("/api/dashboard")
def dashboard(db:Session=Depends(get_db)):
    products=db.query(Product).all(); rows=[product_payload(db,p) for p in products]
    pending=db.query(Requisition).filter_by(status="Pending").count()
    return {"total_products":len(rows),"stock_value":round(sum(p.stock*p.unit_price for p in products),2),"physical_stock":sum(r["physical_stock"] for r in rows),"reserved_stock":sum(r["reserved_stock"] for r in rows),"available_stock":sum(r["available_stock"] for r in rows),"incoming_stock":sum(r["incoming_stock"] for r in rows),"active_orders":db.query(CustomerOrder).filter(CustomerOrder.status.in_(["Reserved","Confirmed"])).count(),"rejected_orders":db.query(CustomerOrder).filter_by(status="Rejected").count(),"pending_transfers":db.query(StockTransfer).filter_by(status="Pending").count(),"pending_requisitions":pending,"low_stock":sum(x["status"]=="Low stock" for x in rows),"out_of_stock":sum(x["status"]=="Out of stock" for x in rows),"alerts":rows}
@app.get("/api/forecast")
def demand_forecast(db:Session=Depends(get_db)):
    return [{**product_payload(db,p),"monthly_demand":round(forecast(db,p)["average_daily_demand"]*30)} for p in db.query(Product).all()]
@app.get("/api/requisitions")
def requisitions(db:Session=Depends(get_db)):
    return [{"id":r.id,"product_id":r.product_id,"product_code":db.get(Product,r.product_id).product_code,"product_name":db.get(Product,r.product_id).name,"supplier":db.get(Supplier,r.supplier_id).name if r.supplier_id and db.get(Supplier,r.supplier_id) else "Unassigned","quantity":r.quantity,"estimated_cost":r.estimated_cost,"status":r.status,"created_on":r.created_on.isoformat()} for r in db.query(Requisition).order_by(Requisition.id.desc()).all()]
@app.post("/api/requisitions")
def create_requisition(body:RequisitionIn,db:Session=Depends(get_db)):
    p=db.get(Product,body.product_id)
    if not p: raise HTTPException(404,"Product not found")
    r=Requisition(product_id=p.id,supplier_id=p.supplier_id,quantity=body.quantity,estimated_cost=round(body.quantity*p.unit_price,2));db.add(r);db.commit();db.refresh(r);return {"id":r.id,"quantity":r.quantity,"estimated_cost":r.estimated_cost,"status":r.status}
@app.patch("/api/requisitions/{rid}")
def update_requisition(rid:int,body:StatusIn,db:Session=Depends(get_db)):
    r=db.get(Requisition,rid)
    if not r: raise HTTPException(404,"Requisition not found")
    if body.status not in {"Pending","Approved","Ordered","Received","Rejected"}: raise HTTPException(422,"Invalid status")
    if r.status=="Received":
        if body.status=="Received": return {"id":r.id,"status":r.status}
        raise HTTPException(409,"A received requisition cannot be reopened or changed")
    r.status=body.status
    if body.status=="Received":
        product=db.get(Product,r.product_id)
        location=db.query(Location).filter_by(code="WH-CENTRAL").first() or db.query(Location).order_by(Location.id).first()
        if not location: raise HTTPException(409,"No inventory location is configured")
        balance=db.query(InventoryBalance).filter_by(product_id=product.id,location_id=location.id).first()
        if not balance:
            balance=InventoryBalance(product_id=product.id,location_id=location.id,physical_stock=0,reserved_stock=0);db.add(balance)
        balance.physical_stock+=r.quantity
        product.stock += r.quantity
        db.add(StockMovement(product_id=product.id,location_id=location.id,movement_type="GoodsReceipt",quantity=r.quantity,reference=f"PR {r.id}"))
    db.commit();return {"id":r.id,"status":r.status}
@app.get("/api/reports")
def reports(db:Session=Depends(get_db)):
    rows=[]
    for p in db.query(Product).all():
        sales=db.query(Sale).filter(Sale.product_id==p.id,Sale.sold_on>=date.today()-timedelta(days=30)).all()
        rows.append({"product_code":p.product_code,"name":p.name,"stock":p.stock,"demand_30d":sum(s.quantity for s in sales),"stock_value":round(p.stock*p.unit_price,2),"status":product_payload(db,p)["status"]})
    return {"products":rows,"monthly_replenishment_cost":round(sum(r.estimated_cost for r in db.query(Requisition).all()),2),"movement":[{"date":(date.today()-timedelta(days=i)).isoformat(),"units":db.query(func.sum(Sale.quantity)).filter(Sale.sold_on==date.today()-timedelta(days=i)).scalar() or 0} for i in range(29,-1,-1)]}

def chat_provider():
    return "openai" if os.getenv("OPENAI_API_KEY") else "local"

def chat_context(db: Session):
    products = [product_payload(db, p) for p in db.query(Product).order_by(Product.product_code).all()]
    return {
        "total_products": len(products),
        "stock_value": round(sum(p["stock"] * p["unit_price"] for p in products), 2),
        "products": products,
        "low_stock": [p for p in products if p["status"] == "Low stock"],
        "out_of_stock": [p for p in products if p["status"] == "Out of stock"],
        "replenishment": [p for p in products if p["suggested_quantity"] > 0],
        "suppliers": [{"name": s.name, "lead_time_days": s.lead_time_days} for s in db.query(Supplier).all()],
    }

def local_inventory_answer(question: str, context: dict) -> str:
    q = question.casefold()
    if any(word in q for word in ("low stock", "low-stock", "low on stock", "stockout", "out of stock", "stock out")):
        items = context["out_of_stock"] + context["low_stock"]
        if not items:
            return "All materials are currently above their reorder points."
        lines = [f"• {p['name']} ({p['product_code']}): {p['stock']} on hand, reorder point {p['reorder_point']}" for p in items]
        return "Materials needing attention:\n" + "\n".join(lines)
    if any(word in q for word in ("replenish", "reorder", "purchase", "buy", "recommend")):
        items = context["replenishment"]
        if not items:
            return "There are no replenishment quantities suggested right now."
        lines = [f"• {p['name']}: request {p['suggested_quantity']} units from {p['supplier_name']} (estimated {p['suggested_quantity'] * p['unit_price']:,.0f} currency units)." for p in items]
        return "Current replenishment suggestions:\n" + "\n".join(lines)
    if "supplier" in q:
        return "Suppliers and typical lead times:\n" + "\n".join(f"• {s['name']}: {s['lead_time_days']} days" for s in context["suppliers"])
    if any(word in q for word in ("value", "valuation", "worth")):
        return f"The current on-hand stock value is {context['stock_value']:,.2f} in the prototype's currency units, across {context['total_products']} materials."
    matched = next((p for p in context["products"] if p["product_code"].casefold() in q or p["name"].casefold() in q), None)
    if matched:
        return (f"{matched['name']} ({matched['product_code']}) has {matched['stock']} units on hand and a reorder point of "
                f"{matched['reorder_point']}. Average demand is {matched['average_daily_demand']} units/day; the "
                f"suggested replenishment is {matched['suggested_quantity']} units from {matched['supplier_name']}.")
    return ("I can help with this prototype's inventory, forecast and purchasing data. Try asking about low-stock materials, "
            "replenishment recommendations, a material ID, suppliers, or total stock value."
            if not q.strip() else "I’m running in local assistant mode because no OpenAI API key is configured. "
            "I can answer questions about low stock, demand forecasts, suppliers, replenishment quantities and stock value.")

def openai_inventory_answer(question: str, context: dict, history: list[ChatMessage]):
    """Call the OpenAI Responses API without exposing the secret to the browser."""
    import urllib.error
    import urllib.request

    messages = [{"role": m.role, "content": m.content} for m in history[-12:] if m.role in {"user", "assistant"}]
    messages.append({"role": "user", "content": question})
    body = {
        "model": os.getenv("OPENAI_MODEL", "gpt-6-luna"),
        "store": False,
        "instructions": (
            "You are SmartStock's inventory planning assistant for a college SAP MM training prototype. "
            "Use only the supplied local inventory context; never claim the app is connected to SAP. "
            "Explain estimates clearly, mention currency is demo data when relevant, and do not create or approve purchase requisitions. "
            "The user must use the app controls for database changes. Current inventory context (JSON): " + json.dumps(context)
        ),
        "input": messages,
    }
    request = urllib.request.Request(
        "https://api.openai.com/v1/responses", data=json.dumps(body).encode("utf-8"),
        headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=35) as response:
        payload = json.loads(response.read().decode("utf-8"))
    text_parts = [part["text"] for item in payload.get("output", []) if item.get("type") == "message"
                  for part in item.get("content", []) if part.get("type") == "output_text" and part.get("text")]
    if not text_parts:
        raise ValueError("The AI provider returned no text response")
    return "\n".join(text_parts)

def serialize_chat_session(session: ChatSession):
    return {"id": session.id, "title": session.title, "created_at": session.created_at.isoformat(), "updated_at": session.updated_at.isoformat()}

@app.get("/api/chat/status")
def chat_status():
    return {"provider": chat_provider(), "ai_enabled": chat_provider() == "openai", "model": os.getenv("OPENAI_MODEL", "gpt-6-luna") if chat_provider() == "openai" else None}

@app.get("/api/chat/sessions")
def list_chat_sessions(db: Session = Depends(get_db)):
    return [serialize_chat_session(s) for s in db.query(ChatSession).order_by(ChatSession.updated_at.desc()).all()]

@app.post("/api/chat/sessions")
def create_chat_session(db: Session = Depends(get_db)):
    session = ChatSession()
    db.add(session); db.commit(); db.refresh(session)
    return serialize_chat_session(session)

@app.get("/api/chat/sessions/{session_id}/messages")
def get_chat_messages(session_id: int, db: Session = Depends(get_db)):
    if not db.get(ChatSession, session_id):
        raise HTTPException(404, "Chat session not found")
    return [{"id": m.id, "role": m.role, "content": m.content, "provider": m.provider, "created_at": m.created_at.isoformat()}
            for m in db.query(ChatMessage).filter_by(session_id=session_id).order_by(ChatMessage.id).all()]

@app.post("/api/chat/sessions/{session_id}/messages")
def send_chat_message(session_id: int, body: ChatMessageIn, db: Session = Depends(get_db)):
    session = db.get(ChatSession, session_id)
    if not session:
        raise HTTPException(404, "Chat session not found")
    question = body.content.strip()
    if not question:
        raise HTTPException(422, "Message cannot be blank")
    previous = db.query(ChatMessage).filter_by(session_id=session_id).order_by(ChatMessage.id).all()
    user_message = ChatMessage(session_id=session_id, role="user", content=question, provider="user")
    db.add(user_message)
    if session.title == "Inventory chat":
        session.title = question[:70] + ("…" if len(question) > 70 else "")
    context = chat_context(db)
    provider = chat_provider()
    try:
        if provider == "openai":
            answer = openai_inventory_answer(question, context, previous)
        else:
            answer = local_inventory_answer(question, context)
    except Exception:
        # Keep the chatbot usable if the optional remote provider is unavailable.
        answer = local_inventory_answer(question, context)
        provider = "local-fallback"
    assistant_message = ChatMessage(session_id=session_id, role="assistant", content=answer, provider=provider)
    db.add(assistant_message); session.updated_at = datetime.now(timezone.utc)
    db.commit(); db.refresh(user_message); db.refresh(assistant_message); db.refresh(session)
    return {"user_message": {"id": user_message.id, "role": user_message.role, "content": user_message.content, "created_at": user_message.created_at.isoformat()},
            "assistant_message": {"id": assistant_message.id, "role": assistant_message.role, "content": assistant_message.content, "provider": provider, "created_at": assistant_message.created_at.isoformat()},
            "session": serialize_chat_session(session)}

@app.delete("/api/chat/sessions/{session_id}")
def delete_chat_session(session_id: int, db: Session = Depends(get_db)):
    session = db.get(ChatSession, session_id)
    if not session:
        raise HTTPException(404, "Chat session not found")
    db.query(ChatMessage).filter_by(session_id=session_id).delete()
    db.delete(session); db.commit()
    return {"deleted": True, "session_id": session_id}
