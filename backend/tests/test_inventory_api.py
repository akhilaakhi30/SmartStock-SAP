"""HTTP workflow coverage using an isolated local SQLite database."""
import os
import tempfile
import unittest
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from app.database import Base, get_db
from app import main
from app.models import CustomerOrder, InventoryBalance, Location, Product
from app.models import Requisition
from app.schemas import RequisitionIn, StatusIn

class Response:
    def __init__(self,data,status_code=200): self.data=data;self.status_code=status_code
    def json(self): return self.data

class LocalApiClient:
    """Invoke the FastAPI endpoint functions against a fresh isolated DB session."""
    def __init__(self,factory): self.factory=factory
    def call(self,method,path,body=None):
        db=self.factory()
        try:
            if method=='GET' and path=='/api/locations': result=main.list_locations(db)
            elif method=='GET' and path=='/api/products': result=main.list_products(db,search='',category='')
            elif method=='GET' and path=='/api/orders': result=main.list_orders(db)
            elif method=='GET' and path=='/api/purchase-orders': result=main.purchase_orders(db)
            elif method=='GET' and path=='/api/transfers': result=main.transfers(db)
            elif method=='GET' and path=='/api/stock-movements': result=main.stock_movements(db,limit=200)
            elif method=='GET' and path=='/api/alerts': result=main.alerts(db)
            elif method=='GET' and path.startswith('/api/locations/') and path.endswith('/inventory'): result=main.location_inventory(int(path.split('/')[3]),db)
            elif method=='POST' and path=='/api/orders': result=asyncio.run(main.create_order(body,db))
            elif method=='POST' and path=='/api/transfers': result=asyncio.run(main.create_transfer(body,db))
            elif method=='POST' and path=='/api/purchase-orders': result=asyncio.run(main.add_purchase_order(body,db))
            elif method=='POST' and path=='/api/requisitions': result=main.create_requisition(RequisitionIn(**body),db)
            elif method=='PATCH' and '/api/orders/' in path: result=asyncio.run(main.update_order(int(path.rsplit('/',1)[1]),body,db))
            elif method=='PATCH' and '/api/transfers/' in path: result=asyncio.run(main.update_transfer(int(path.rsplit('/',1)[1]),body,db))
            elif method=='PATCH' and '/api/purchase-orders/' in path: result=asyncio.run(main.update_purchase_order(int(path.rsplit('/',1)[1]),body,db))
            elif method=='PATCH' and '/api/requisitions/' in path: result=main.update_requisition(int(path.rsplit('/',1)[1]),StatusIn(**body),db)
            else: raise AssertionError(f'Unmapped test API: {method} {path}')
            return Response(result)
        except Exception as exc:
            from fastapi import HTTPException
            if isinstance(exc,HTTPException): return Response({'detail':exc.detail},exc.status_code)
            raise
        finally: db.close()
    def get(self,path): return self.call('GET',path)
    def post(self,path,json): return self.call('POST',path,json)
    def patch(self,path,json): return self.call('PATCH',path,json)

class InventoryApiTests(unittest.TestCase):
    def setUp(self):
        handle, self.path = tempfile.mkstemp(suffix=".db"); os.close(handle)
        self.engine=create_engine(f"sqlite:///{self.path}",connect_args={"check_same_thread":False,"timeout":30})
        Base.metadata.create_all(self.engine)
        self.factory=sessionmaker(bind=self.engine,autoflush=False,autocommit=False)
        db=self.factory(); self.north=Location(code="N",name="North"); self.south=Location(code="S",name="South")
        db.add_all([self.north,self.south]);db.flush()
        self.product=Product(product_code="MAT-1",name="Training material",category="Demo",stock=8,min_stock=2,max_stock=20,unit_price=10,lead_time_days=4)
        db.add(self.product);db.flush();self.product_id=self.product.id;self.north_id=self.north.id;self.south_id=self.south.id
        db.add_all([InventoryBalance(product_id=self.product_id,location_id=self.north_id,physical_stock=5,reserved_stock=0),InventoryBalance(product_id=self.product_id,location_id=self.south_id,physical_stock=3,reserved_stock=0)]);db.commit();db.close()
        def override():
            db=self.factory()
            try: yield db
            finally: db.close()
        self.client=LocalApiClient(self.factory)

    def tearDown(self):
        self.engine.dispose()
        try: os.remove(self.path)
        except OSError: pass

    def assert_stock_consistent(self):
        db=self.factory()
        try:
            product=db.get(Product,self.product_id)
            balances=db.query(InventoryBalance).filter_by(product_id=self.product_id).all()
            self.assertEqual(product.stock,sum(b.physical_stock for b in balances))
            self.assertTrue(all(b.physical_stock>=b.reserved_stock>=0 for b in balances))
            payload=main.product_payload(db,product)
            self.assertEqual(payload['physical_stock'],sum(b.physical_stock for b in balances))
            self.assertEqual(payload['available_stock'],sum(b.physical_stock-b.reserved_stock for b in balances))
        finally: db.close()

    def test_locations_and_location_balance(self):
        self.assertEqual(len(self.client.get('/api/locations').json()),2)
        self.assertEqual(self.client.get(f'/api/locations/{self.north_id}/inventory').json()['items'][0]['available_stock'],5)

    def test_successful_order_reserves_available_stock(self):
        r=self.client.post('/api/orders',json={'product_id':self.product_id,'quantity':4,'idempotency_key':'success'})
        self.assertEqual(r.json()['status'],'Reserved')
        self.assertEqual(self.client.get('/api/locations/%s/inventory'%self.north_id).json()['items'][0]['available_stock'],1)
        self.assert_stock_consistent()

    def test_idempotent_retry_does_not_reserve_twice(self):
        body={'product_id':self.product_id,'quantity':4,'idempotency_key':'retry'}
        first=self.client.post('/api/orders',json=body).json(); second=self.client.post('/api/orders',json=body).json()
        self.assertEqual(first['id'],second['id'])
        self.assertEqual(self.client.get('/api/locations/%s/inventory'%self.north_id).json()['items'][0]['available_stock'],1)

    def test_idempotency_key_with_different_request_conflicts(self):
        body={'product_id':self.product_id,'quantity':2,'idempotency_key':'conflict'}
        self.client.post('/api/orders',json=body)
        self.assertEqual(self.client.post('/api/orders',json={**body,'quantity':3}).status_code,409)

    def test_insufficient_stock_rejected_without_overselling(self):
        r=self.client.post('/api/orders',json={'product_id':self.product_id,'quantity':10,'idempotency_key':'too-many','location_id':self.north_id})
        self.assertEqual(r.json()['status'],'Rejected')
        self.assertEqual(self.client.get('/api/locations/%s/inventory'%self.north_id).json()['items'][0]['available_stock'],5)

    def test_concurrent_reservations_cannot_oversell(self):
        def reserve(key):
            return self.client.post('/api/orders',json={'product_id':self.product_id,'quantity':5,'idempotency_key':key}).json()['status']
        with ThreadPoolExecutor(max_workers=2) as pool: statuses=list(pool.map(reserve,['race-a','race-b']))
        self.assertEqual(statuses.count('Reserved'),1)
        self.assertEqual(statuses.count('Rejected'),1)
        db=self.factory()
        try: self.assertEqual(sum(b.physical_stock-b.reserved_stock for b in db.query(InventoryBalance).all()),3)
        finally: db.close()
        self.assert_stock_consistent()

    def test_confirm_fulfill_decrements_physical_stock(self):
        order=self.client.post('/api/orders',json={'product_id':self.product_id,'quantity':2,'idempotency_key':'fulfill'}).json()
        self.client.patch(f"/api/orders/{order['id']}",json={'status':'Confirmed'})
        self.assertEqual(self.client.patch(f"/api/orders/{order['id']}",json={'status':'Fulfilled'}).status_code,200)
        self.assertEqual(self.client.get(f'/api/locations/{self.north_id}/inventory').json()['items'][0]['physical_stock'],3)
        self.assert_stock_consistent()

    def test_cancel_releases_reservation(self):
        order=self.client.post('/api/orders',json={'product_id':self.product_id,'quantity':3,'idempotency_key':'cancel'}).json()
        self.client.patch(f"/api/orders/{order['id']}",json={'status':'Cancelled'})
        self.assertEqual(self.client.get(f'/api/locations/{self.north_id}/inventory').json()['items'][0]['available_stock'],5)
        self.assert_stock_consistent()

    def test_expired_reservation_is_released_on_order_refresh(self):
        order=self.client.post('/api/orders',json={'product_id':self.product_id,'quantity':3,'idempotency_key':'expires'}).json()
        db=self.factory()
        try:
            row=db.get(CustomerOrder,order['id']);row.expires_at=datetime.now(timezone.utc)-timedelta(minutes=1);db.commit()
        finally: db.close()
        rows=self.client.get('/api/orders').json()
        self.assertEqual(next(r for r in rows if r['id']==order['id'])['status'],'Expired')
        self.assertEqual(self.client.get(f'/api/locations/{self.north_id}/inventory').json()['items'][0]['available_stock'],5)

    def test_transfer_reserves_then_moves_units_between_locations(self):
        transfer=self.client.post('/api/transfers',json={'product_id':self.product_id,'quantity':2,'source_location_id':self.north_id,'destination_location_id':self.south_id}).json()
        self.client.patch(f"/api/transfers/{transfer['id']}",json={'status':'Received'})
        north=self.client.get(f'/api/locations/{self.north_id}/inventory').json()['items'][0]
        south=self.client.get(f'/api/locations/{self.south_id}/inventory').json()['items'][0]
        self.assertEqual((north['physical_stock'],south['physical_stock']),(3,5))
        self.assert_stock_consistent()

    def test_incoming_purchase_order_counts_and_receipt_adds_stock(self):
        po=self.client.post('/api/purchase-orders',json={'product_id':self.product_id,'quantity':6,'location_id':self.north_id}).json()
        self.assertEqual(sum(p['incoming_stock'] for p in self.client.get('/api/products').json()),6)
        self.client.patch(f"/api/purchase-orders/{po['id']}",json={'status':'Received'})
        self.assertEqual(self.client.get(f'/api/locations/{self.north_id}/inventory').json()['items'][0]['physical_stock'],11)
        self.assert_stock_consistent()

    def test_requisition_receipt_updates_balance_once_even_when_retried(self):
        created=self.client.post('/api/requisitions',json={'product_id':self.product_id,'quantity':4}).json()
        rid=created['id']
        self.client.patch(f'/api/requisitions/{rid}',json={'status':'Received'})
        self.client.patch(f'/api/requisitions/{rid}',json={'status':'Received'})
        self.assert_stock_consistent()
        self.assertEqual(self.client.get('/api/products').json()[0]['physical_stock'],12)
        self.assertEqual(sum(1 for m in self.client.get('/api/stock-movements').json() if m['reference']==f'PR {rid}'),1)

    def test_movements_and_stock_alerts_are_exposed(self):
        order=self.client.post('/api/orders',json={'product_id':self.product_id,'quantity':2,'idempotency_key':'movement'}).json()
        self.client.patch(f"/api/orders/{order['id']}",json={'status':'Confirmed'})
        self.client.patch(f"/api/orders/{order['id']}",json={'status':'Fulfilled'})
        movements=self.client.get('/api/stock-movements').json()
        self.assertTrue(any(m['type']=='GoodsIssue' for m in movements))
        self.assertIsInstance(self.client.get('/api/alerts').json(),list)

if __name__=='__main__': unittest.main()
