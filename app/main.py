import os, secrets, hashlib, asyncio, zipfile, io, uuid, hmac
from contextlib import asynccontextmanager
from datetime import datetime, date, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from io import BytesIO
from typing import Literal
from fastapi import FastAPI, HTTPException, Depends, Request, UploadFile, File, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, StreamingResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import select, func
from sqlalchemy.orm import Session, selectinload
from PIL import Image, ImageOps, UnidentifiedImageError
from .models import (ROOT,DATA,SessionLocal,init_db,now,Admin,LoginSession,Product,Photo,
                     Sale,SaleLine,Delivery,Notification,GenerationJob,GeneratedImage,Audit,PushSubscription,PaymentRecord,WholesaleProfile,BranchStock,BranchTransfer,SupplierCatalogUpdate,SupplierAlert,SupplierWatchItem,SupplierWatchAlert,CatalogEntry)
from .security import (authenticated,check_csrf,resolve,hash_token,new_login,login_allowed,failed_login,verify_pass)
from .worker import worker_loop,FILES
from .excel_export import products_excel
from .wholesale_poster import create_wholesale_poster
from . import storage
from .office import router as office_router

socket_clients=set()
async def broadcast():
    for s in list(socket_clients):
        try: await s.send_json({'event':'changed'})
        except Exception: socket_clients.discard(s)

@asynccontextmanager
async def lifespan(app):
    if os.getenv('MEGABOT_REQUIRE_PERSISTENCE')=='1':
        from .models import engine
        if engine.dialect.name != 'postgresql' or not storage.is_remote():
            raise RuntimeError('Producción exige PostgreSQL + Storage privado; se evita iniciar con SQLite o disco efímero')
    init_db()
    if storage.is_remote():
        await asyncio.to_thread(storage.verify)
    runner=asyncio.create_task(worker_loop(broadcast))
    yield
    runner.cancel()
    try: await runner
    except asyncio.CancelledError: pass

app=FastAPI(title='MegaBot - Panel privado',lifespan=lifespan,docs_url=None,redoc_url=None)
app.mount('/static',StaticFiles(directory=ROOT/'app'/'static'),name='static')
app.include_router(office_router)

@app.middleware('http')
async def headers(request,call_next):
    response=await call_next(request)
    response.headers['X-Content-Type-Options']='nosniff'
    response.headers['Referrer-Policy']='no-referrer'
    response.headers['X-Frame-Options']='DENY'
    # No almacenar respuestas privadas con datos de ventas, clientes o inventario.
    # Las fotografías protegidas se pueden reutilizar solo en caché privada del navegador.
    if request.method == 'GET' and response.status_code == 200 and request.url.path.startswith('/api/photos/'):
        response.headers['Cache-Control'] = 'private, max-age=900'
        response.headers['Vary'] = 'Cookie'
    elif request.method == 'GET' and response.status_code == 200 and request.url.path.startswith('/catalogo/foto/'):
        response.headers['Cache-Control'] = 'public, max-age=300'
    elif request.method == 'GET' and response.status_code == 200 and request.url.path.startswith('/static/'):
        response.headers['Cache-Control'] = 'public, max-age=300'
    else:
        response.headers['Cache-Control'] = 'no-store'
    response.headers['Content-Security-Policy']="default-src 'self'; img-src 'self' data: blob:; connect-src 'self' ws: wss:; script-src 'self'; style-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
    return response

def get_db():
    with SessionLocal() as db: yield db

def money(v):
    try:
        d=Decimal(str(v))
        if not d.is_finite() or d<0 or d>Decimal('9999999999.99'): raise ValueError()
        return d.quantize(Decimal('0.01'))
    except (InvalidOperation,ValueError,TypeError):
        raise HTTPException(422,'Monto inválido')

def serial_product(p):
    return {'id':p.id,'sku':p.sku,'name':p.name,'category':p.category,'description':p.description,
            'sale_price':float(p.sale_price),'purchase_cost':float(p.purchase_cost),'stock':p.stock,
            'active':p.active,'home_location':p.home_location,
            'supplier_status':p.supplier_status,'supplier_stock':p.supplier_stock,
            'supplier_unit_price':float(p.supplier_unit_price) if p.supplier_unit_price is not None else None,
            'supplier_review_note':p.supplier_review_note,
            'supplier_checked_at':p.supplier_checked_at.isoformat() if p.supplier_checked_at else None,
            'photos':[{'id':ph.id,'url':f'/api/photos/{ph.id}'} for ph in p.photos]}

def serial_sale(s):
    items=[{'product_id':l.product_id,'name':l.product_name,'quantity':l.quantity,'unit_price':float(l.unit_price),'unit_cost':float(l.unit_cost)} for l in s.lines]
    subtotal=sum(l['quantity']*l['unit_price'] for l in items)
    cost=sum(l['quantity']*l['unit_cost'] for l in items)
    total=subtotal+float(s.extra_income)
    expenses=float(s.transport_cost+s.other_expenses)
    return {'id':s.id,'client':s.client,'phone':s.phone,'payment_method':s.payment_method,'paid_amount':float(s.paid_amount),
            'transport_cost':float(s.transport_cost),'other_expenses':float(s.other_expenses),'extra_income':float(s.extra_income),
            'status':s.status,'location':s.location,'created_at':s.created_at.isoformat(),'items':items,'subtotal':subtotal,'total':total,
            'balance':round(max(total-float(s.paid_amount),0),2),'profit':round(total-cost-expenses,2)}

def audit(db,user,action,detail=''):
    db.add(Audit(admin_id=user['id'],action=action,detail=detail[:500]))

@app.get('/')
def home(): return FileResponse(ROOT/'app'/'static'/'index.html')

@app.get('/oficina')
def office_page(user=Depends(authenticated)):
    """Panel AI Office disponible únicamente para administradores autenticados."""
    return FileResponse(ROOT/'app'/'static'/'office.html')

# El escaparate comparte productos con MegaBot pero mantiene precios y publicación
# independientes. La API pública NO entrega costos, inventario interno ni proveedor.
@app.get('/catalogo')
def customer_catalog():
    return FileResponse(ROOT/'app'/'static'/'catalogo.html')

@app.get('/catalogo/mayoristas')
def wholesale_customer_catalog():
    """Escaparate mayorista, conectado a los productos del catálogo público."""
    return FileResponse(ROOT/'app'/'static'/'catalogo.html')

class CatalogPublishInput(BaseModel):
    published: bool = False
    available: bool = True
    available_units: int | None = Field(default=None,ge=0,le=1000000)
    price_unit: Decimal | None = Field(default=None,gt=0,le=9999999999)
    price_three: Decimal | None = Field(default=None,gt=0,le=9999999999)
    price_dozen: Decimal | None = Field(default=None,gt=0,le=9999999999)
    price_case: Decimal | None = Field(default=None,gt=0,le=9999999999)
    case_units: int | None = Field(default=None,ge=2,le=100000)

def catalog_admin_row(product,entry):
    return {
        'product_id':product.id,'sku':product.sku,'name':product.name,
        'category':product.category,'description':product.description,
        'sale_price_existing':float(product.sale_price),
        'own_stock':product.stock,
        'photos':[{'id':ph.id,'url':f'/api/photos/{ph.id}'} for ph in product.photos],
        'published':bool(entry.published) if entry else False,
        'wholesale_only':product.supplier_status=='agotado' or product.supplier_stock==0,
        'available':bool(entry.available) if entry else True,
        'available_units':entry.available_units if entry else None,
        'price_unit':float(entry.price_unit) if entry and entry.price_unit is not None else None,
        'price_three':float(entry.price_three) if entry and entry.price_three is not None else None,
        'price_dozen':float(entry.price_dozen) if entry and entry.price_dozen is not None else None,
        'price_case':float(entry.price_case) if entry and entry.price_case is not None else None,
        'case_units':entry.case_units if entry else None
    }

@app.get('/api/catalogo/admin')
def catalog_admin_products(user=Depends(authenticated),db:Session=Depends(get_db)):
    rows=db.execute(
        select(Product,CatalogEntry).outerjoin(CatalogEntry,CatalogEntry.product_id==Product.id)
        .options(selectinload(Product.photos)).order_by(Product.id.desc())
    ).all()
    return [catalog_admin_row(product,entry) for product,entry in rows]

@app.put('/api/catalogo/admin/{product_id}')
async def publish_catalog_product(product_id:int,data:CatalogPublishInput,
                                  user=Depends(check_csrf),db:Session=Depends(get_db)):
    product=db.scalar(select(Product).where(Product.id==product_id).options(selectinload(Product.photos)))
    if not product:raise HTTPException(404,'Producto no encontrado')
    if data.published:
        if not product.active:raise HTTPException(422,'Activa el producto antes de publicarlo')
        if not product.photos:raise HTTPException(422,'Agrega una fotografía en MegaBot antes de publicarlo')
        if data.price_unit is None:raise HTTPException(422,'El precio por unidad es obligatorio para publicar')
    if (data.price_case is None)!=(data.case_units is None):
        raise HTTPException(422,'Para precio por cajón, especifica precio total y unidades por cajón')
    entry=db.get(CatalogEntry,product_id)
    if entry is None:
        entry=CatalogEntry(product_id=product_id)
        db.add(entry)
    entry.published=data.published
    entry.available=data.available
    entry.available_units=data.available_units
    for key in ('price_unit','price_three','price_dozen','price_case'):
        value=getattr(data,key)
        setattr(entry,key,money(value) if value is not None else None)
    entry.case_units=data.case_units
    entry.updated_at=datetime.now(timezone.utc)
    audit(db,user,'catalog.publish',f'{product.sku}: {"publicado" if entry.published else "oculto"}')
    db.commit()
    await broadcast()
    return catalog_admin_row(product,entry)

@app.get('/api/catalogo/publico')
def public_catalog(modo:Literal['menor','mayor']='menor',db:Session=Depends(get_db)):
    """Catálogo público: los agotados del proveedor se muestran solo a mayoristas,
    como referencia y sin permitir que se pidan. Nunca exponer datos privados."""
    stmt=(
        select(Product,CatalogEntry)
        .join(CatalogEntry,CatalogEntry.product_id==Product.id)
        .where(Product.active.is_(True),CatalogEntry.published.is_(True),
               CatalogEntry.price_unit.is_not(None))
        .options(selectinload(Product.photos)).order_by(Product.id.desc())
        .limit(400)
    )
    if modo=='menor':
        # La cantidad del proveedor es independiente del stock propio. La política
        # comercial pide ocultar estos artículos en el escaparate minorista.
        stmt=stmt.where(Product.supplier_status!='agotado',
                        (Product.supplier_stock.is_(None) | (Product.supplier_stock!=0)))
    rows=db.execute(stmt).all()
    return {'currency':'BOB','store':'Mega Compra',
            'whatsapp':'59165129194',
            'products':[{
                'id':product.id,
                'sku':product.sku,
                'name':product.name,
                'category':product.category,
                'description':product.description,
                'wholesale_only':product.supplier_status=='agotado' or product.supplier_stock==0,
                'available':(bool(entry.available) and
                             (entry.available_units is None or entry.available_units>0) and
                             product.supplier_status!='agotado' and product.supplier_stock!=0),
                'available_units':(0 if product.supplier_status=='agotado' or product.supplier_stock==0
                                    else entry.available_units),
                'price_unit':float(entry.price_unit),
                'price_three':float(entry.price_three) if entry.price_three is not None else None,
                'price_dozen':float(entry.price_dozen) if entry.price_dozen is not None else None,
                'price_case':float(entry.price_case) if entry.price_case is not None else None,
                'case_units':entry.case_units,
                'photos':[f'/catalogo/foto/{photo.id}' for photo in product.photos[:6]]
            } for product,entry in rows]}

@app.get('/catalogo/foto/{photo_id}')
def public_catalog_photo(photo_id:int):
    # Soltar la conexión SQL antes de descargar desde Storage. Las fotos pueden
    # tardar en llegar y mantener sesiones abiertas agotaba el pool bajo carga.
    with SessionLocal() as db:
        filename=db.scalar(
            select(Photo.filename).join(Product,Photo.product_id==Product.id)
            .join(CatalogEntry,CatalogEntry.product_id==Product.id)
            .where(Photo.id==photo_id,Product.active.is_(True),
                   CatalogEntry.published.is_(True),CatalogEntry.price_unit.is_not(None))
        )
    if filename is None:
        raise HTTPException(404,'Fotografía no publicada')
    try:
        return Response(storage.read(filename,'originales'),media_type='image/jpeg',
                        headers={'Cache-Control':'public, max-age=300'})
    except (FileNotFoundError,RuntimeError):
        raise HTTPException(503,'Fotografía temporalmente no disponible')

@app.get('/sw.js')
def mobile_service_worker():
    """Service worker de alcance raíz para instalar MegaBot en Android."""
    return FileResponse(
        ROOT/'app'/'static'/'sw.js',
        media_type='application/javascript',
        headers={'Service-Worker-Allowed':'/','Cache-Control':'no-cache'}
    )


class LoginInput(BaseModel):
    username:str
    password:str

@app.post('/api/login')
async def login(data:LoginInput,request:Request,db:Session=Depends(get_db)):
    ip=request.client.host if request.client else 'unknown'
    login_allowed(ip)
    user=db.scalar(select(Admin).where(Admin.username==data.username.strip().lower()))
    if not user or not user.active or not verify_pass(data.password,user.password_hash):
        failed_login(ip)
        raise HTTPException(401,'Usuario o contraseña incorrectos')
    token,csrf=new_login(user.id)
    response={'username':user.username,'display_name':user.display_name,'csrf':csrf}
    from fastapi.responses import JSONResponse
    res=JSONResponse(response)
    res.set_cookie('megabot_session',token,httponly=True,secure=os.getenv('COOKIE_SECURE')=='1',samesite='strict',max_age=3*86400,path='/')
    res.set_cookie('megabot_csrf',csrf,httponly=False,secure=os.getenv('COOKIE_SECURE')=='1',samesite='strict',max_age=3*86400,path='/')
    audit(db,{'id':user.id},'login')
    db.commit()
    return res


# Seguro de arranque de una única cuenta: el administrador elige su contraseña.
# Un token fuerte en MEGABOT_SETUP_TOKEN habilita SOLO la primera cuenta.
class SetupAdminInput(BaseModel):
    setup_token: str = Field(min_length=12, max_length=250)
    username: str = Field(min_length=3, max_length=70)
    display_name: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=12, max_length=200)

class AdditionalAdminInput(BaseModel):
    username: str = Field(min_length=3,max_length=70)
    display_name: str = Field(min_length=1,max_length=100)
    password: str = Field(min_length=12,max_length=200)

def validate_new_admin(data, db):
    username=data.username.strip().lower()
    display_name=data.display_name.strip()
    if not username.replace('_','').isalnum() or not display_name:
        raise HTTPException(422,'Usuario o nombre inválido')
    if db.scalar(select(Admin).where(Admin.username == username)):
        raise HTTPException(409,'El nombre de usuario ya existe')
    from .security import ph
    return Admin(username=username,display_name=display_name,password_hash=ph.hash(data.password))

@app.get('/api/setup/status')
def setup_status(db: Session=Depends(get_db)):
    count=db.scalar(select(func.count()).select_from(Admin)) or 0
    return {'needs_setup':count==0,'setup_available':count==0 and bool(os.getenv('MEGABOT_SETUP_TOKEN'))}

@app.post('/api/setup/admin',status_code=201)
def bootstrap_admin(data:SetupAdminInput,request:Request,db:Session=Depends(get_db)):
    configured=os.getenv('MEGABOT_SETUP_TOKEN','')
    origin=request.headers.get('origin','').rstrip('/')
    allow=os.getenv('ALLOWED_ORIGIN','').rstrip('/')
    if origin and allow and origin!=allow:
        raise HTTPException(403,'Origen de instalación no autorizado')
    if not configured or not hmac.compare_digest(data.setup_token,configured):
        raise HTTPException(403,'Código de configuración inválido')
    # El token no puede crear más cuentas después de activar MegaBot.
    if db.scalar(select(func.count()).select_from(Admin)):
        raise HTTPException(409,'MegaBot ya tiene un administrador. Inicia sesión.')
    admin=validate_new_admin(data,db)
    db.add(admin)
    db.flush()
    db.add(Audit(admin_id=admin.id,action='admin.bootstrap',detail='Administrador principal configurado'))
    db.commit()
    return {'ok':True}

@app.get('/api/admins')
def list_admins(user=Depends(authenticated),db:Session=Depends(get_db)):
    return [{'username':a.username,'display_name':a.display_name,'active':a.active}
            for a in db.scalars(select(Admin).order_by(Admin.id))]

@app.post('/api/admins',status_code=201)
async def create_additional_admin(data:AdditionalAdminInput,user=Depends(check_csrf),db:Session=Depends(get_db)):
    if (db.scalar(select(func.count()).select_from(Admin)) or 0)>=3:
        raise HTTPException(409,'MegaBot admite un máximo de tres administradores')
    admin=validate_new_admin(data,db)
    db.add(admin)
    audit(db,user,'admin.create',admin.username)
    db.commit()
    await broadcast()
    return {'ok':True}

@app.get('/api/me')
def me(request:Request,user=Depends(authenticated),db:Session=Depends(get_db)):
    token=request.cookies.get('megabot_session','')
    sess=db.scalar(select(LoginSession).where(LoginSession.token_hash==hash_token(token)))
    # El CSRF se devuelve en /api/login y no en cada GET para no almacenarlo reversible en DB.
    return {'username':user['username'],'display_name':user['name'],'session_valid':True,'csrf':request.cookies.get('megabot_csrf','')}

@app.post('/api/logout')
async def logout(request:Request,user=Depends(check_csrf),db:Session=Depends(get_db)):
    token=request.cookies.get('megabot_session','')
    row=db.scalar(select(LoginSession).where(LoginSession.token_hash==hash_token(token)))
    if row: db.delete(row)
    audit(db,user,'logout');db.commit()
    from fastapi.responses import JSONResponse
    response=JSONResponse({'ok':True}); response.delete_cookie('megabot_session',path='/'); response.delete_cookie('megabot_csrf',path='/')
    return response

class TransferIn(BaseModel):
    product_id: int = Field(gt=0)
    quantity: int = Field(ge=1, le=1000000)
    source_location: Literal['tienda','lapaz'] = 'tienda'

@app.get('/api/branches/lapaz')
def lapaz_stock(user=Depends(authenticated),db:Session=Depends(get_db)):
    stocks={str(v.product_id):v.stock for v in db.scalars(select(BranchStock)).all()}
    moves=db.scalars(select(BranchTransfer).order_by(BranchTransfer.id.desc()).limit(30)).all()
    names={p.id:(p.sku,p.name) for p in db.scalars(select(Product).where(Product.id.in_([t.product_id for t in moves]))).all()} if moves else {}
    return {'stocks':stocks,'transfers':[{'id':t.id,'sku':names.get(t.product_id,('',''))[0],
            'name':names.get(t.product_id,('',''))[1],'quantity':t.quantity,
            'source':t.source_location,'target':t.target_location,'created_at':t.created_at.isoformat()}
            for t in moves]}

@app.post('/api/branches/lapaz/transfer',status_code=201)
async def transfer_stock(data:TransferIn,user=Depends(check_csrf),db:Session=Depends(get_db)):
    # El candado sobre el producto serializa traslados y ventas de ambos locales.
    p=db.scalar(select(Product).where(Product.id==data.product_id).with_for_update())
    if not p or not p.active:raise HTTPException(404,'Producto no disponible')
    branch=db.scalar(select(BranchStock).where(BranchStock.product_id==p.id).with_for_update())
    if not branch:
        branch=BranchStock(product_id=p.id,stock=0)
        db.add(branch)
        db.flush()
    if data.source_location=='tienda':
        if p.stock<data.quantity:raise HTTPException(409,f'Stock insuficiente en Tienda: {p.stock} unidades')
        p.stock-=data.quantity
        branch.stock+=data.quantity
        dest='lapaz'
    else:
        if branch.stock<data.quantity:raise HTTPException(409,f'Stock insuficiente en La Paz: {branch.stock} unidades')
        branch.stock-=data.quantity
        p.stock+=data.quantity
        dest='tienda'
    db.add(BranchTransfer(product_id=p.id,admin_id=user['id'],source_location=data.source_location,
                          target_location=dest,quantity=data.quantity))
    audit(db,user,'stock.transfer',f'{p.sku}: {data.quantity} ud. {data.source_location} -> {dest}')
    db.commit()
    await broadcast()
    return {'ok':True,'sku':p.sku,'tienda_stock':p.stock,'lapaz_stock':branch.stock}

class ProductInput(BaseModel):
    # Ignorado al crear: TDA- se asigna en el servidor. Se acepta para compatibilidad con clientes antiguos.
    sku:str|None=Field(default=None,max_length=60)
    name:str=Field(min_length=2,max_length=180)
    category:str=Field(default='Otros',max_length=80)
    description:str=Field(default='',max_length=2000)
    sale_price:Decimal=Field(ge=0)
    purchase_cost:Decimal=Field(ge=0)
    stock:int=Field(ge=0,le=1_000_000)
    # Datos del proveedor: separados del costo real y de las existencias propias.
    supplier_stock:int|None=Field(default=None,ge=0,le=1_000_000)
    supplier_unit_price:Decimal|None=Field(default=None,ge=0,le=9999999999.99)

@app.post('/api/branches/lapaz/products', status_code=201)
async def new_lapaz_product(data:ProductInput,user=Depends(check_csrf),db:Session=Depends(get_db)):
    """Nuevo producto exclusivo de la sucursal: el stock inicial es de La Paz, no de Tienda."""
    p=Product(sku='PENDIENTE-'+secrets.token_hex(12),home_location='lapaz',
              name=data.name.strip(),category=data.category.strip(),description=data.description,
              sale_price=money(data.sale_price),purchase_cost=money(data.purchase_cost),stock=0)
    db.add(p);db.flush()
    code=f'LPZ-{p.id:06d}'
    if db.scalar(select(Product.id).where(Product.sku==code)):
        code=f'LPZ-{p.id:06d}-{secrets.token_hex(3).upper()}'
    p.sku=code
    db.add(BranchStock(product_id=p.id,stock=data.stock))
    audit(db,user,'lapaz.product.create',p.sku)
    db.commit();await broadcast()
    result=serial_product(p);result['lapaz_stock']=data.stock
    return result

@app.put('/api/branches/lapaz/products/{product_id}')
async def edit_lapaz_product(product_id:int,data:ProductInput,user=Depends(check_csrf),db:Session=Depends(get_db)):
    p=db.scalar(select(Product).where(Product.id==product_id).with_for_update())
    if not p or p.home_location!='lapaz':raise HTTPException(404,'Producto propio de La Paz no encontrado')
    branch=db.scalar(select(BranchStock).where(BranchStock.product_id==p.id).with_for_update())
    if not branch:
        branch=BranchStock(product_id=p.id,stock=0);db.add(branch)
    for key in ('name','category','description'):
        setattr(p,key,getattr(data,key).strip())
    p.sale_price=money(data.sale_price);p.purchase_cost=money(data.purchase_cost)
    branch.stock=data.stock
    audit(db,user,'lapaz.product.update',p.sku)
    db.commit();await broadcast()
    result=serial_product(p);result['lapaz_stock']=branch.stock
    return result

@app.get('/api/products')
def products(user=Depends(authenticated),db:Session=Depends(get_db)):
    rows=db.scalars(select(Product).options(selectinload(Product.photos)).order_by(Product.id.asc())).all()
    return [serial_product(p) for p in rows]

@app.get('/api/products/excel')
def export_products_excel(user=Depends(authenticated),db:Session=Depends(get_db)):
    """Una exportación .xlsx actualizada en cada descarga; no guarda copias duplicadas."""
    rows=db.scalars(select(Product).order_by(Product.id)).all()
    branch_qty={x.product_id:x.stock for x in db.scalars(select(BranchStock)).all()}
    content=products_excel(rows,branch_qty)
    return StreamingResponse(content,
        media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        headers={'Content-Disposition':'attachment; filename="MegaBot_Inventario.xlsx"',
                 'Cache-Control':'no-store'})

@app.post('/api/products',status_code=201)
async def new_product(data:ProductInput,user=Depends(check_csrf),db:Session=Depends(get_db)):
    # El ID de la fila evita carreras entre administradores y mantiene los códigos estables.
    supplier_price=money(data.supplier_unit_price) if data.supplier_unit_price is not None else None
    supplier_quantity=data.supplier_stock
    p=Product(sku='PENDIENTE-'+secrets.token_hex(12),name=data.name.strip(),
              category=data.category.strip(),description=data.description,
              sale_price=money(data.sale_price),purchase_cost=money(data.purchase_cost),stock=data.stock,
              supplier_stock=supplier_quantity,supplier_unit_price=supplier_price,
              supplier_status=('agotado' if supplier_quantity==0 else 'disponible' if supplier_quantity is not None else 'sin_revisar'),
              supplier_checked_at=now() if supplier_quantity is not None or supplier_price is not None else None)
    db.add(p);db.flush()
    if supplier_quantity is not None or supplier_price is not None:
        db.add(SupplierCatalogUpdate(
            product_id=p.id,old_supplier_stock=None,new_supplier_stock=supplier_quantity,
            old_supplier_unit_price=None,new_supplier_unit_price=supplier_price,
            source_label='Registro manual de datos de importadora',admin_id=user['id']))
    code=f'TDA-{p.id:06d}'
    # Protección adicional si hay códigos antiguos importados con este mismo valor.
    if db.scalar(select(Product.id).where(Product.sku==code)):
        code=f'TDA-{p.id:06d}-{secrets.token_hex(3).upper()}'
    p.sku=code
    audit(db,user,'product.create',p.sku);db.commit()
    await broadcast();return serial_product(p)

@app.put('/api/products/{product_id}')
async def edit_product(product_id:int,data:ProductInput,user=Depends(check_csrf),db:Session=Depends(get_db)):
    p=db.get(Product,product_id)
    if not p: raise HTTPException(404,'Producto no encontrado')
    if p.home_location=='lapaz':raise HTTPException(409,'Edita este producto desde Sucursal La Paz')
    # SKU permanente, incluso en las actualizaciones del producto.
    for key in ('name','category','description','stock'):
        setattr(p,key,getattr(data,key).strip() if isinstance(getattr(data,key),str) else getattr(data,key))
    p.sale_price=money(data.sale_price);p.purchase_cost=money(data.purchase_cost)
    # Clientes antiguos pueden editar el producto sin suministrar datos del proveedor.
    # En ese caso conservamos los datos existentes.
    fields=data.model_fields_set
    if 'supplier_stock' in fields or 'supplier_unit_price' in fields:
        old_qty=p.supplier_stock
        old_price=p.supplier_unit_price
        if 'supplier_stock' in fields:
            p.supplier_stock=data.supplier_stock
            p.supplier_status=('agotado' if data.supplier_stock==0 else 'disponible'
                               if data.supplier_stock is not None else 'sin_revisar')
        if 'supplier_unit_price' in fields:
            p.supplier_unit_price=(money(data.supplier_unit_price)
                                   if data.supplier_unit_price is not None else None)
        if p.supplier_stock!=old_qty or p.supplier_unit_price!=old_price:
            p.supplier_checked_at=now()
            db.add(SupplierCatalogUpdate(
                product_id=p.id,old_supplier_stock=old_qty,new_supplier_stock=p.supplier_stock,
                old_supplier_unit_price=old_price,new_supplier_unit_price=p.supplier_unit_price,
                source_label='Edición manual de datos de importadora',admin_id=user['id']))
    audit(db,user,'product.update',str(product_id));db.commit();await broadcast()
    return serial_product(p)


# Seguimiento del proveedor externo (WhatsApp). Este registro NO es el inventario.
# Las capturas verificadas se incorporarán mediante un adaptador autorizado.
WATCH_SOURCE = 'whatsapp_59163247283'
WATCH_URL = 'https://wa.me/c/59163247283'

class SupplierWatchRowInput(BaseModel):
    external_id: str = Field(min_length=1,max_length=180)
    title: str = Field(min_length=1,max_length=240)
    base_price: Decimal | None = Field(default=None,ge=0,le=9999999999.99)
    available_units: int | None = Field(default=None,ge=0,le=1000000)

class SupplierWatchSnapshotInput(BaseModel):
    items: list[SupplierWatchRowInput] = Field(min_length=1,max_length=1500)
    complete: bool = False

@app.get('/api/supplier/watch')
def list_supplier_watch(user=Depends(authenticated),db:Session=Depends(get_db)):
    """Solo administradores. Las existencias del proveedor nunca son stock propio."""
    rows=db.scalars(select(SupplierWatchItem)
        .where(SupplierWatchItem.source_key==WATCH_SOURCE)
        .order_by(SupplierWatchItem.listed.desc(),SupplierWatchItem.title.asc()).limit(1500)).all()
    alerts=db.execute(select(SupplierWatchAlert,SupplierWatchItem.title)
        .join(SupplierWatchItem,SupplierWatchAlert.item_id==SupplierWatchItem.id)
        .where(SupplierWatchItem.source_key==WATCH_SOURCE)
        .order_by(SupplierWatchAlert.id.desc()).limit(400)).all()
    pending=db.scalar(select(func.count()).select_from(SupplierWatchAlert)
        .join(SupplierWatchItem,SupplierWatchAlert.item_id==SupplierWatchItem.id)
        .where(SupplierWatchItem.source_key==WATCH_SOURCE,SupplierWatchAlert.reviewed_at.is_(None))) or 0
    last_seen=max((p.last_seen_at for p in rows),default=None)
    return {
        'source_url':WATCH_URL,
        'automatic_connection':False,
        'connection_status':'pendiente_de_acceso_al_catalogo',
        'last_imported_at':last_seen.isoformat() if last_seen else None,
        'pending_count':pending,
        'items':[{
            'id':p.id,'external_id':p.external_id,'title':p.title,
            'base_price':float(p.base_price) if p.base_price is not None else None,
            'available_units':p.available_units,'listed':p.listed,
            'first_seen_at':p.first_seen_at.isoformat(),
            'last_seen_at':p.last_seen_at.isoformat(),
        } for p in rows],
        'alerts':[{
            'id':a.id,'item_id':a.item_id,'title':title,'kind':a.kind,
            'old_base_price':float(a.old_base_price) if a.old_base_price is not None else None,
            'new_base_price':float(a.new_base_price) if a.new_base_price is not None else None,
            'old_available_units':a.old_available_units,
            'new_available_units':a.new_available_units,
            'old_title':a.old_title,'new_title':a.new_title,
            'created_at':a.created_at.isoformat(),
            'reviewed_at':a.reviewed_at.isoformat() if a.reviewed_at else None,
        } for a,title in alerts]
    }

@app.post('/api/supplier/watch/snapshot')
async def record_supplier_watch_snapshot(data:SupplierWatchSnapshotInput,
    user=Depends(check_csrf),db:Session=Depends(get_db)):
    """Comparación de una captura VERIFICADA. Nunca inserta en public.products.
    'complete' solo se permite si se examinó todo el catálogo; evita falsos retiros.
    No significa que exista una conexión automática de WhatsApp.
    """
    incoming={}
    for row in data.items:
        key=row.external_id.strip()
        title=row.title.strip()
        if not key or not title:raise HTTPException(422,'Identificador y título obligatorios')
        if key in incoming:raise HTTPException(422,'Identificadores duplicados en la captura')
        incoming[key]=(title,money(row.base_price) if row.base_price is not None else None,row.available_units)
    existing={p.external_id:p for p in db.scalars(select(SupplierWatchItem)
        .where(SupplierWatchItem.source_key==WATCH_SOURCE)).all()}
    baseline=len(existing)==0
    observed=datetime.now(timezone.utc)
    counts={'nuevos':0,'retirados':0,'reposiciones':0,'precios':0,'cantidades':0,'titulos':0}
    def mark(p,kind,oldprice=None,newprice=None,oldunits=None,newunits=None,oldtitle=None,newtitle=None):
        db.add(SupplierWatchAlert(item_id=p.id,kind=kind,
            old_base_price=oldprice,new_base_price=newprice,
            old_available_units=oldunits,new_available_units=newunits,
            old_title=oldtitle,new_title=newtitle))
    for key,(title,price,units) in incoming.items():
        p=existing.get(key)
        if p is None:
            p=SupplierWatchItem(source_key=WATCH_SOURCE,external_id=key,title=title,
                base_price=price,available_units=units,listed=True,first_seen_at=observed,last_seen_at=observed)
            db.add(p);db.flush()
            if not baseline:
                mark(p,'nuevo',newprice=price,newunits=units,newtitle=title)
                counts['nuevos']+=1
            continue
        if not p.listed:
            mark(p,'repuesto',newprice=price,newunits=units,newtitle=title)
            counts['reposiciones']+=1
        if p.base_price!=price:
            mark(p,'precio',oldprice=p.base_price,newprice=price)
            counts['precios']+=1
        if p.available_units!=units:
            mark(p,'cantidad',oldunits=p.available_units,newunits=units)
            counts['cantidades']+=1
        if p.title!=title:
            mark(p,'titulo',oldtitle=p.title,newtitle=title)
            counts['titulos']+=1
        p.title=title;p.base_price=price;p.available_units=units
        p.listed=True;p.last_seen_at=observed
    if data.complete and not baseline:
        for key,p in existing.items():
            if key not in incoming and p.listed:
                p.listed=False
                mark(p,'retirado',oldprice=p.base_price,oldunits=p.available_units,oldtitle=p.title)
                counts['retirados']+=1
    audit(db,user,'supplier.watch.snapshot',str(counts)[:490])
    db.commit()
    await broadcast()
    return {'ok':True,'baseline':baseline,'complete':data.complete,
        'items_observed':len(incoming),'changes':counts}

class SupplierWatchReviewInput(BaseModel):
    reviewed: bool = True

@app.post('/api/supplier/watch/alerts/{alert_id}/review')
async def review_supplier_watch_alert(alert_id:int,data:SupplierWatchReviewInput,
    user=Depends(check_csrf),db:Session=Depends(get_db)):
    item=db.get(SupplierWatchAlert,alert_id)
    if not item:raise HTTPException(404,'Novedad no encontrada')
    supplier=db.get(SupplierWatchItem,item.item_id)
    if not supplier or supplier.source_key!=WATCH_SOURCE:raise HTTPException(404,'Novedad no encontrada')
    item.reviewed_at=datetime.now(timezone.utc) if data.reviewed else None
    audit(db,user,'supplier.watch.review',f'{alert_id}: {data.reviewed}')
    db.commit();await broadcast()
    return {'id':alert_id,'reviewed':data.reviewed}


class SupplierAlertReviewInput(BaseModel):
    reviewed: bool = True

@app.get('/api/supplier/alerts')
def list_supplier_alerts(user=Depends(authenticated),db:Session=Depends(get_db)):
    """Centro de acciones para Marketplace. Las alertas se detectan en PostgreSQL."""
    rows=db.execute(
        select(SupplierAlert,Product.sku,Product.name)
        .join(Product,SupplierAlert.product_id==Product.id)
        .order_by(SupplierAlert.id.desc()).limit(350)
    ).all()
    pending=db.scalar(
        select(func.count()).select_from(SupplierAlert)
        .where(SupplierAlert.reviewed_at.is_(None))
    ) or 0
    return {
        'pending_count':pending,
        'items':[
            {
                'id':a.id,'product_id':a.product_id,'sku':sku,'product_name':name,
                'kind':a.kind,'old_supplier_stock':a.old_supplier_stock,
                'new_supplier_stock':a.new_supplier_stock,
                'old_supplier_unit_price':float(a.old_supplier_unit_price) if a.old_supplier_unit_price is not None else None,
                'new_supplier_unit_price':float(a.new_supplier_unit_price) if a.new_supplier_unit_price is not None else None,
                'source_label':a.source_label,
                'created_at':a.created_at.isoformat(),
                'reviewed_at':a.reviewed_at.isoformat() if a.reviewed_at else None
            }
            for a,sku,name in rows
        ],
    }

@app.post('/api/supplier/alerts/{alert_id}/review')
async def review_supplier_alert(alert_id:int, data:SupplierAlertReviewInput,
                                user=Depends(check_csrf), db:Session=Depends(get_db)):
    """Solo marca la gestión en MegaBot; no publica ni elimina anuncios de Facebook."""
    alert=db.get(SupplierAlert,alert_id)
    if not alert:
        raise HTTPException(404,'Alerta no encontrada')
    if data.reviewed:
        if alert.reviewed_at is None:
            alert.reviewed_at=datetime.now(timezone.utc)
            alert.reviewed_by=user['id']
    else:
        alert.reviewed_at=None
        alert.reviewed_by=None
    audit(db,user,'supplier.alert.review',f'{alert_id}: {data.reviewed}')
    db.commit()
    await broadcast()
    return {'id':alert.id,'reviewed':alert.reviewed_at is not None,
            'reviewed_at':alert.reviewed_at.isoformat() if alert.reviewed_at else None}

class SupplierStatusInput(BaseModel):
    status: Literal['disponible','agotado','sin_revisar']

@app.get('/api/supplier/history')
def supplier_catalog_history(user=Depends(authenticated),db:Session=Depends(get_db)):
    """Auditoría de proveedor disponible únicamente a administradores autenticados."""
    rows=db.execute(
        select(SupplierCatalogUpdate,Product.name,Product.sku,Admin.display_name)
        .join(Product,SupplierCatalogUpdate.product_id==Product.id)
        .outerjoin(Admin,SupplierCatalogUpdate.admin_id==Admin.id)
        .order_by(SupplierCatalogUpdate.id.desc()).limit(200)
    ).all()
    return [{
        'id':h.id,'product_id':h.product_id,'product_name':name,'sku':sku,
        'old_supplier_stock':h.old_supplier_stock,'new_supplier_stock':h.new_supplier_stock,
        'old_supplier_unit_price':float(h.old_supplier_unit_price) if h.old_supplier_unit_price is not None else None,
        'new_supplier_unit_price':float(h.new_supplier_unit_price) if h.new_supplier_unit_price is not None else None,
        'source_label':h.source_label,'admin_name':admin_name,
        'recorded_at':h.recorded_at.isoformat()
    } for h,name,sku,admin_name in rows]

@app.post('/api/products/{product_id}/supplier-status')
async def set_product_supplier_status(product_id:int,data:SupplierStatusInput,user=Depends(check_csrf),db:Session=Depends(get_db)):
    """Disponibilidad de la importadora, independiente de las existencias físicas y ventas."""
    p=db.get(Product,product_id)
    if not p: raise HTTPException(404,'Producto no encontrado')
    old_qty=p.supplier_stock
    old_price=p.supplier_unit_price
    p.supplier_status=data.status
    p.supplier_checked_at=now()
    if data.status=='agotado':
        p.supplier_stock=0
    db.add(SupplierCatalogUpdate(
        product_id=p.id,old_supplier_stock=old_qty,new_supplier_stock=p.supplier_stock,
        old_supplier_unit_price=old_price,new_supplier_unit_price=p.supplier_unit_price,
        source_label='Cambio manual de estado de importadora',admin_id=user['id']))
    audit(db,user,'supplier.status',f'{p.sku}: {data.status}')
    db.commit()
    await broadcast()
    return {'id':p.id,'supplier_status':p.supplier_status,'supplier_stock':p.supplier_stock}

class SupplierCatalogInput(BaseModel):
    supplier_stock: int | None = Field(default=None, ge=0, le=1000000)
    supplier_unit_price: Decimal | None = Field(default=None, ge=0, le=9999999999.99)
    status: Literal['disponible','agotado','sin_revisar'] = 'disponible'

@app.put('/api/products/{product_id}/supplier-catalog')
async def update_supplier_catalog(product_id:int,data:SupplierCatalogInput,
                                  user=Depends(check_csrf),db:Session=Depends(get_db)):
    """Metadatos de la importadora: nunca modifican existencias, ventas ni costo de inventario."""
    product=db.get(Product,product_id)
    if not product:
        raise HTTPException(404,'Producto no encontrado')
    old_qty=product.supplier_stock
    old_price=product.supplier_unit_price
    product.supplier_stock=0 if data.status=='agotado' else data.supplier_stock
    product.supplier_unit_price=money(data.supplier_unit_price) if data.supplier_unit_price is not None else None
    product.supplier_status=data.status
    product.supplier_checked_at=now()
    db.add(SupplierCatalogUpdate(
        product_id=product.id,old_supplier_stock=old_qty,new_supplier_stock=product.supplier_stock,
        old_supplier_unit_price=old_price,new_supplier_unit_price=product.supplier_unit_price,
        source_label='Edición manual del catálogo',admin_id=user['id']))
    audit(db,user,'supplier.catalog',f'{product.sku}: proveedor={product.supplier_stock}; estado={data.status}')
    db.commit()
    await broadcast()
    return serial_product(product)

@app.post('/api/products/{product_id}/archive')
async def archive_product(product_id:int,user=Depends(check_csrf),db:Session=Depends(get_db)):
    p=db.get(Product,product_id)
    if not p:raise HTTPException(404,'Producto no encontrado')
    p.active=False;audit(db,user,'product.archive',str(product_id));db.commit();await broadcast()
    return {'ok':True}

@app.post('/api/products/photos/batch',status_code=201)
async def import_product_photos_zip(archive:UploadFile=File(...),user=Depends(check_csrf),db:Session=Depends(get_db)):
    """Importa fotografías mediante un ZIP con nombres <ID>.jpg. Nunca publica ni altera stock/precios."""
    if not (archive.filename or '').lower().endswith('.zip'):
        raise HTTPException(422,'Selecciona un archivo ZIP con fotografías nombradas por ID (ej.: 143.jpg)')
    payload=await archive.read(20*1024*1024+1)
    if len(payload)>20*1024*1024:
        raise HTTPException(413,'El ZIP debe pesar como máximo 20 MB')
    prepared=[]
    seen=set()
    try:
        with zipfile.ZipFile(BytesIO(payload)) as zf:
            items=[info for info in zf.infolist() if not info.is_dir() and info.filename not in ('LEEME.txt','README.txt','__MACOSX/')]
            if not items or len(items)>50:
                raise HTTPException(422,'El ZIP debe contener entre 1 y 50 fotografías')
            if sum(info.file_size for info in items)>64*1024*1024:
                raise HTTPException(413,'Las fotografías descomprimidas superan 64 MB')
            for info in items:
                filename=info.filename
                base,period,extension=filename.rpartition('.')
                if ('/' in filename or '\\' in filename or not period
                    or not base.isdecimal() or extension.lower() not in ('jpg','jpeg','png','webp')):
                    raise HTTPException(422,f'Nombre incorrecto: {filename}. Usa 143.jpg, 180.png, etc.')
                product_id=int(base)
                if product_id<=0 or product_id in seen:
                    raise HTTPException(422,f'Código repetido o inválido en ZIP: {base}')
                seen.add(product_id)
                if not 0<info.file_size<=8*1024*1024:
                    raise HTTPException(413,f'Archivo demasiado grande o vacío: {filename}')
                with zf.open(info) as fp:
                    raw=fp.read(8*1024*1024+1)
                if len(raw)>8*1024*1024:
                    raise HTTPException(413,f'Imagen mayor a 8 MB: {filename}')
                try:
                    with Image.open(BytesIO(raw)) as im:
                        if im.format not in ('JPEG','PNG','WEBP'):
                            raise ValueError('Formato de imagen no aceptado')
                        im.verify()
                    with Image.open(BytesIO(raw)) as im:
                        if im.width*im.height>24_000_000:
                            raise ValueError('Resolución demasiado grande')
                        im=ImageOps.exif_transpose(im).convert('RGB')
                        im.thumbnail((1800,1800))
                        output=BytesIO()
                        im.save(output,format='JPEG',quality=89)
                        prepared.append((product_id,output.getvalue()))
                except (UnidentifiedImageError,ValueError,OSError):
                    raise HTTPException(422,f'Fotografía inválida: {filename}')
    except (zipfile.BadZipFile,zipfile.LargeZipFile):
        raise HTTPException(422,'El archivo ZIP está dañado o no es válido')

    to_save=[]
    skipped=[]
    for product_id,raw in prepared:
        product=db.scalar(select(Product).options(selectinload(Product.photos)).where(Product.id==product_id))
        if product is None:
            raise HTTPException(422,f'El producto ID {product_id} no existe en MegaBot')
        if product.photos:
            skipped.append({'id':product_id,'reason':'Ya tiene una fotografía; no se reemplazó'})
            continue
        to_save.append((product,raw))
    uploaded=[]
    try:
        for product,raw in to_save:
            filename=uuid.uuid4().hex+'.jpg'
            await asyncio.to_thread(storage.save,filename,raw,'originales')
            uploaded.append(filename)
            product.photos.append(Photo(filename=filename))
        audit(db,user,'photo.import_zip',f'Importadas {len(uploaded)} fotografías, omitidas {len(skipped)}')
        db.commit()
        await broadcast()
        return {'ok':True,'imported_count':len(uploaded),
                'imported_product_ids':[product.id for product,_ in to_save],
                'skipped_count':len(skipped),'skipped':skipped}
    except Exception:
        db.rollback()
        for filename in uploaded:
            try:
                await asyncio.to_thread(storage.delete,filename,'originales')
            except Exception:
                pass
        raise


@app.post('/api/products/{product_id}/photos',status_code=201)
async def add_photos(product_id:int,photos:list[UploadFile]=File(...),user=Depends(check_csrf),db:Session=Depends(get_db)):
    p=db.scalar(select(Product).options(selectinload(Product.photos)).where(Product.id==product_id))
    if not p: raise HTTPException(404,'Producto no encontrado')
    if not photos or len(photos)+len(p.photos)>20: raise HTTPException(422,'Límite de 20 fotos por producto')
    validated=[]
    for f in photos:
        raw=await f.read(8*1024*1024+1)
        if len(raw)>8*1024*1024: raise HTTPException(413,'Máximo 8 MB por fotografía')
        try:
            with Image.open(BytesIO(raw)) as im:
                if im.format not in ('JPEG','PNG','WEBP'):raise ValueError('Formato no permitido')
                im.verify()
            with Image.open(BytesIO(raw)) as im:
                if im.width*im.height>24_000_000:raise ValueError('Resolución demasiado grande')
                im=ImageOps.exif_transpose(im).convert('RGB');im.thumbnail((1800,1800))
                output=BytesIO(); im.save(output,format='JPEG',quality=89)
                validated.append(output.getvalue())
        except (UnidentifiedImageError,ValueError,OSError):
            raise HTTPException(422,'Solo JPG, PNG y WEBP válidas')
    created=[]
    try:
        for raw in validated:
            name=uuid.uuid4().hex+'.jpg'; await asyncio.to_thread(storage.save,name,raw,'originales');created.append(name)
            p.photos.append(Photo(filename=name))
        audit(db,user,'photo.upload',f'producto {product_id}, fotos {len(created)}')
        db.commit();await broadcast();return {'ok':True,'count':len(created)}
    except Exception:
        db.rollback()
        for n in created:
            try:await asyncio.to_thread(storage.delete,n,'originales')
            except Exception:pass
        raise

@app.get('/api/photos/{photo_id}')
def serve_photo(photo_id:int,user=Depends(authenticated),db:Session=Depends(get_db)):
    p=db.get(Photo,photo_id)
    if not p:raise HTTPException(404,'Foto no encontrada')
    filename=p.filename
    # No reservar una conexión de base de datos mientras descarga una foto.
    db.close()
    try:return Response(storage.read(filename,'originales'),media_type='image/jpeg')
    except (FileNotFoundError,RuntimeError):raise HTTPException(404,'Fotografía no disponible')

@app.delete('/api/photos/{photo_id}')
async def remove_photo(photo_id:int,user=Depends(check_csrf),db:Session=Depends(get_db)):
    p=db.get(Photo,photo_id)
    if not p:raise HTTPException(404,'Foto no encontrada')
    try:await asyncio.to_thread(storage.delete,p.filename,'originales')
    except (FileNotFoundError,RuntimeError) as exc:
        raise HTTPException(502,'No se pudo borrar la fotografía: reintenta') from exc
    db.delete(p); audit(db,user,'photo.remove',str(photo_id));db.commit()
    await broadcast();return {'ok':True}


# Mayoristas: los mismos productos, fotos y unidades se comparten con Inventario.
class WholesaleInput(BaseModel):
    name: str = Field(min_length=2, max_length=180)
    category: str = Field(default='Mayoristas', max_length=80)
    description: str = Field(default='', max_length=2000)
    stock: int = Field(ge=0, le=1_000_000)  # en unidades, NO en cajones
    sale_price: Decimal = Field(ge=0, le=9999999999)
    purchase_cost: Decimal = Field(ge=0, le=9999999999)
    other_unit_cost: Decimal = Field(default=0, ge=0, le=9999999999)
    units_per_pack: int = Field(ge=1, le=100000)
    units_per_carton: int = Field(ge=1, le=100000)
    min_wholesale_qty: int = Field(ge=1, le=100000)
    wholesale_unit_price: Decimal = Field(ge=0, le=9999999999)
    pack_total_price: Decimal = Field(ge=0, le=9999999999)
    carton_total_price: Decimal = Field(ge=0, le=9999999999)
    colors: str = Field(default='', max_length=350)
    supplier: str = Field(default='', max_length=160)

def _wholesale_prices(p, profile):
    from decimal import ROUND_HALF_UP
    unit_cost = p.purchase_cost + profile.other_unit_cost
    def profit(amount, units):
        return float((amount - unit_cost * units).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))
    def margin(amount, units):
        if not amount: return None
        return float(((amount - unit_cost * units) / amount * 100).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))
    return {
      'unit_cost': float(unit_cost),
      'retail_profit':profit(p.sale_price, 1), 'retail_margin_percent':margin(p.sale_price,1),
      'wholesale_profit':profit(profile.wholesale_unit_price,1),
      'wholesale_margin_percent':margin(profile.wholesale_unit_price,1),
      'pack_profit':profit(profile.pack_total_price,profile.units_per_pack),
      'pack_margin_percent':margin(profile.pack_total_price,profile.units_per_pack),
      'carton_profit':profit(profile.carton_total_price,profile.units_per_carton),
      'carton_margin_percent':margin(profile.carton_total_price,profile.units_per_carton),
    }

def serial_wholesale(p,profile):
    return {
       'id':profile.id, 'product_id':p.id, 'sku':p.sku, 'name':p.name,
       'category':p.category, 'description':p.description,
       'stock':p.stock, 'active':p.active, 'photo':p.photos[0].id if p.photos else None,
       'sale_price':float(p.sale_price), 'purchase_cost':float(p.purchase_cost),
       'other_unit_cost':float(profile.other_unit_cost),
       'units_per_pack':profile.units_per_pack,'units_per_carton':profile.units_per_carton,
       'min_wholesale_qty':profile.min_wholesale_qty,
       'wholesale_unit_price':float(profile.wholesale_unit_price),
       'pack_total_price':float(profile.pack_total_price),
       'carton_total_price':float(profile.carton_total_price),
       'colors':profile.colors, 'supplier':profile.supplier,
       **_wholesale_prices(p,profile)
    }

def apply_wholesale_fields(p,profile,data):
    p.name=data.name.strip();p.category=data.category.strip() or 'Mayoristas'
    p.description=data.description.strip();p.stock=data.stock
    p.sale_price=money(data.sale_price);p.purchase_cost=money(data.purchase_cost)
    for k in ('units_per_pack','units_per_carton','min_wholesale_qty'):
        setattr(profile,k,getattr(data,k))
    for k in ('wholesale_unit_price','pack_total_price','carton_total_price','other_unit_cost'):
        setattr(profile,k,money(getattr(data,k)))
    profile.colors=', '.join(dict.fromkeys(c.strip() for c in data.colors.split(',') if c.strip()))[:350]
    profile.supplier=data.supplier.strip()

@app.get('/api/wholesale')
def list_wholesale(user=Depends(authenticated),db:Session=Depends(get_db)):
    rows=db.execute(select(WholesaleProfile,Product).join(Product, WholesaleProfile.product_id==Product.id)
          .options(selectinload(Product.photos)).order_by(WholesaleProfile.id.desc())).all()
    return [serial_wholesale(p,profile) for profile,p in rows]

@app.post('/api/wholesale',status_code=201)
async def create_wholesale(data:WholesaleInput,user=Depends(check_csrf),db:Session=Depends(get_db)):
    # Crear primero el producto asigna un ID atómico; código único, sin contador inseguro.
    p=Product(sku='PENDIENTE-'+secrets.token_hex(12),name=data.name.strip(),
              category=data.category.strip() or 'Mayoristas',description=data.description.strip(),
              sale_price=money(data.sale_price),purchase_cost=money(data.purchase_cost),stock=data.stock)
    profile=WholesaleProfile(product_id=0)
    db.add(p);db.flush()
    code=f'MAY-{p.id:06d}'
    if db.scalar(select(Product.id).where(Product.sku==code)):
        code=f'MAY-{p.id:06d}-{secrets.token_hex(3).upper()}'
    p.sku=code
    profile.product_id=p.id
    apply_wholesale_fields(p,profile,data)
    db.add(profile);db.flush()
    audit(db,user,'wholesale.create',p.sku);db.commit()
    await broadcast()
    db.refresh(p)
    return serial_wholesale(p,profile)

@app.put('/api/wholesale/{profile_id}')
async def update_wholesale(profile_id:int,data:WholesaleInput,user=Depends(check_csrf),db:Session=Depends(get_db)):
    profile=db.get(WholesaleProfile,profile_id)
    if not profile:raise HTTPException(404,'Producto mayorista no encontrado')
    p=db.scalar(select(Product).options(selectinload(Product.photos)).where(Product.id==profile.product_id))
    if not p:raise HTTPException(404,'Producto no encontrado')
    apply_wholesale_fields(p,profile,data)
    audit(db,user,'wholesale.update',p.sku);db.commit()
    await broadcast()
    return serial_wholesale(p,profile)

@app.get('/api/wholesale/{profile_id}/poster')
def wholesale_poster(profile_id:int,style:Literal['premium','oferta']='premium',
                     user=Depends(authenticated),db:Session=Depends(get_db)):
    profile=db.get(WholesaleProfile,profile_id)
    if not profile:raise HTTPException(404,'Producto mayorista no encontrado')
    p=db.scalar(select(Product).options(selectinload(Product.photos)).where(Product.id==profile.product_id))
    if not p or not p.photos:raise HTTPException(422,'Sube primero una fotografía real del producto')
    from tempfile import TemporaryDirectory
    try:
        original=storage.read(p.photos[0].filename,'originales')
    except (FileNotFoundError,RuntimeError):raise HTTPException(404,'Fotografía no disponible')
    with TemporaryDirectory() as folder:
        photo_path=Path(folder)/'original.jpg'
        photo_path.write_bytes(original)
        content=create_wholesale_poster(photo_path,p,profile,style)
    return StreamingResponse(BytesIO(content),media_type='image/jpeg',headers={
        'Content-Disposition':f'attachment; filename="MegaCompra_{p.sku}_{style}.jpg"',
        'Cache-Control':'no-store'})

@app.get('/api/products/{product_id}/draft')
def draft(product_id:int,user=Depends(authenticated),db:Session=Depends(get_db)):
    p=db.get(Product,product_id)
    if not p:raise HTTPException(404,'Producto no encontrado')
    title=f'{p.name} – Bs {p.sale_price:.2f}'
    text=(f'{p.name}. {p.description.strip()}\n\nPrecio: Bs {p.sale_price:.2f}. '
          'Consulta disponibilidad por mensaje privado. Entregas y envíos previa coordinación.')
    tik=f'✨ {p.name} a Bs {p.sale_price:.2f}. Consulta por mensaje. #MegaCompra #Bolivia #Ofertas'
    return {'facebook_title':title,'facebook_description':text,'tiktok_caption':tik,
            'note':'Textos de plantilla sin IA. No revelan costos ni ganancias.'}

@app.post('/api/products/{product_id}/draft-ai')
async def draft_with_ai(product_id:int,user=Depends(check_csrf),db:Session=Depends(get_db)):
    """Generación real y opcional de textos mediante API pagada, nunca de costos privados."""
    key=os.getenv('OPENAI_API_KEY')
    if not key: raise HTTPException(422,'Falta OPENAI_API_KEY; puedes utilizar los textos de plantilla sin costo de IA.')
    p=db.get(Product,product_id)
    if not p:raise HTTPException(404,'Producto no encontrado')
    from openai import OpenAI
    import json
    prompt=(f'Producto: {p.name}\nCategoría: {p.category}\nCaracterísticas reales: {p.description}\n'
            f'Precio público: Bs {p.sale_price:.2f}\nRedes: Facebook Marketplace y TikTok.\n'
            'Escribe SOLO un objeto JSON con campos facebook_title, facebook_description y tiktok_caption. '
            'Redacta en español de Bolivia, atractivo pero natural. NO inventes funcionalidades, marcas, '
            'especificaciones, garantías, rebajas ni stock. No incluyas costos, gastos o ganancias. '
            'Incluye precio exacto y llamados a consultar disponibilidad. Publicación manual.')
    try:
        def call():
            client=OpenAI(api_key=key,timeout=45,max_retries=1)
            resp=client.chat.completions.create(model=os.getenv('TEXT_MODEL','gpt-4.1-mini'),
                messages=[{'role':'system','content':'Eres redactora profesional de productos. Responde JSON válido únicamente.'},
                          {'role':'user','content':prompt}],response_format={'type':'json_object'})
            return json.loads(resp.choices[0].message.content)
        result=await asyncio.to_thread(call)
        for k in ('facebook_title','facebook_description','tiktok_caption'):
            if not isinstance(result.get(k),str):raise ValueError('Respuesta incompleta')
        audit(db,user,'ad.generate_ai',str(product_id));db.commit()
        return {k:result[k][:3000] for k in ('facebook_title','facebook_description','tiktok_caption')}
    except Exception as e:
        raise HTTPException(502,f'No se pudo generar texto con IA: {str(e)[:180]}')

class SaleItemIn(BaseModel):
    product_id:int
    quantity:int=Field(ge=1,le=100000)
class SaleIn(BaseModel):
    client:str=Field(default='Cliente',max_length=140)
    phone:str=Field(default='',max_length=40)
    payment_method:Literal['Efectivo','QR','Transferencia','Pendiente']='Efectivo'
    paid_amount:Decimal=Field(ge=0)
    transport_cost:Decimal=Field(default=0,ge=0)
    other_expenses:Decimal=Field(default=0,ge=0)
    extra_income:Decimal=Field(default=0,ge=0)
    items:list[SaleItemIn]=Field(min_length=1,max_length=30)
    location:Literal['tienda','lapaz']='tienda'

@app.post('/api/sales',status_code=201)
async def create_sale(data:SaleIn,user=Depends(check_csrf),db:Session=Depends(get_db)):
    ids=[x.product_id for x in data.items]
    if len(set(ids))!=len(ids):raise HTTPException(422,'No repitas el mismo producto: aumenta su cantidad')
    products=db.scalars(select(Product).where(Product.id.in_(ids)).with_for_update()).all()
    by_id={p.id:p for p in products}
    branch_map={}
    if data.location=='lapaz':
        branch_map={b.product_id:b for b in db.scalars(select(BranchStock).where(BranchStock.product_id.in_(ids)).with_for_update()).all()}
    subtotal=Decimal('0')
    for item in data.items:
        p=by_id.get(item.product_id)
        if not p or not p.active:raise HTTPException(422,f'Producto {item.product_id} no disponible')
        available=(branch_map.get(p.id).stock if branch_map.get(p.id) else 0) if data.location=='lapaz' else p.stock
        if available<item.quantity:raise HTTPException(409,f'Sin stock suficiente en {"La Paz" if data.location=="lapaz" else "Tienda"}: {p.name} ({available} disponibles)')
        subtotal+=p.sale_price*item.quantity
    total=subtotal+money(data.extra_income)
    if money(data.paid_amount)>total:raise HTTPException(422,'Pago mayor al total de la venta')
    s=Sale(client=data.client.strip() or 'Cliente',phone=data.phone.strip(),payment_method=data.payment_method,
           paid_amount=money(data.paid_amount),transport_cost=money(data.transport_cost),
           other_expenses=money(data.other_expenses),extra_income=money(data.extra_income),location=data.location)
    db.add(s);db.flush()
    if s.paid_amount>0:
        db.add(PaymentRecord(sale_id=s.id,admin_id=user['id'],amount=s.paid_amount,method=s.payment_method))
    for item in data.items:
        p=by_id[item.product_id]
        if data.location=='lapaz':branch_map[p.id].stock-=item.quantity
        else:p.stock-=item.quantity
        s.lines.append(SaleLine(product_id=p.id,product_name=p.name,quantity=item.quantity,
                                unit_price=p.sale_price,unit_cost=p.purchase_cost))
    audit(db,user,'sale.create',str(s.id))
    db.commit();await broadcast();return serial_sale(s)

@app.get('/api/sales')
def get_sales(user=Depends(authenticated),db:Session=Depends(get_db)):
    sales=db.scalars(select(Sale).options(selectinload(Sale.lines)).order_by(Sale.id.desc()).limit(500)).all()
    return [serial_sale(s) for s in sales]

@app.post('/api/sales/{sale_id}/cancel')
async def cancel_sale(sale_id:int,user=Depends(check_csrf),db:Session=Depends(get_db)):
    s=db.scalar(select(Sale).options(selectinload(Sale.lines)).where(Sale.id==sale_id).with_for_update())
    if not s:raise HTTPException(404,'Venta no encontrada')
    if s.status=='Cancelada':raise HTTPException(409,'Ya estaba cancelada')
    for line in sorted(s.lines,key=lambda x:x.product_id):
        p=db.scalar(select(Product).where(Product.id==line.product_id).with_for_update())
        if p:
            if s.location=='lapaz':
                branch=db.scalar(select(BranchStock).where(BranchStock.product_id==p.id).with_for_update())
                if not branch:
                    branch=BranchStock(product_id=p.id,stock=0);db.add(branch)
                branch.stock+=line.quantity
            else:p.stock+=line.quantity
    s.status='Cancelada';audit(db,user,'sale.cancel',str(sale_id));db.commit();await broadcast()
    return {'ok':True}

class PaymentIn(BaseModel):
    amount:Decimal=Field(gt=0)
    method:Literal['Efectivo','QR','Transferencia']='QR'

@app.post('/api/sales/{sale_id}/payments')
async def add_payment(sale_id:int,data:PaymentIn,user=Depends(check_csrf),db:Session=Depends(get_db)):
    s=db.scalar(select(Sale).options(selectinload(Sale.lines)).where(Sale.id==sale_id).with_for_update())
    if not s or s.status!='Confirmada':raise HTTPException(404,'No se encontró una venta activa')
    amount=money(data.amount)
    if amount<=0:raise HTTPException(422,'Ingresa un abono positivo')
    total=sum((line.quantity*line.unit_price for line in s.lines),Decimal('0'))+s.extra_income
    if s.paid_amount+amount>total:raise HTTPException(422,'El abono supera el saldo por cobrar')
    s.paid_amount+=amount
    db.add(PaymentRecord(sale_id=s.id,admin_id=user['id'],amount=amount,method=data.method))
    audit(db,user,'sale.payment',f'venta {s.id}, Bs {amount:.2f}, {data.method}')
    db.commit();await broadcast()
    return serial_sale(s)

class PasswordChange(BaseModel):
    old_password:str
    new_password:str=Field(min_length=12,max_length=128)

@app.post('/api/change-password')
async def change_password(data:PasswordChange,user=Depends(check_csrf),db:Session=Depends(get_db)):
    from .security import ph
    admin=db.get(Admin,user['id'])
    if not verify_pass(data.old_password,admin.password_hash):raise HTTPException(403,'Contraseña anterior incorrecta')
    if data.old_password==data.new_password:raise HTTPException(422,'Elige una contraseña diferente')
    admin.password_hash=ph.hash(data.new_password)
    # Revocar otros dispositivos; la sesión actual permanece para confirmar éxito.
    for s in db.scalars(select(LoginSession).where(LoginSession.admin_id==admin.id)):
        db.delete(s)
    audit(db,user,'password.changed');db.commit()
    from fastapi.responses import JSONResponse
    res=JSONResponse({'ok':True,'message':'Contraseña actualizada; vuelve a iniciar sesión.'})
    res.delete_cookie('megabot_session',path='/');res.delete_cookie('megabot_csrf',path='/')
    await broadcast()
    return res

class DeliveryIn(BaseModel):
    sale_id:int|None=None
    client:str=Field(min_length=1,max_length=140)
    location:str=Field(min_length=1,max_length=250)
    scheduled_at:datetime
    notes:str=Field(default='',max_length=500)
    phone:str=Field(default='',max_length=40)
    product_summary:str=Field(default='',max_length=240)

@app.post('/api/deliveries',status_code=201)
async def create_delivery(data:DeliveryIn,user=Depends(check_csrf),db:Session=Depends(get_db)):
    if data.sale_id and not db.get(Sale,data.sale_id):raise HTTPException(422,'Venta no encontrada')
    d=Delivery(sale_id=data.sale_id,client=data.client,location=data.location,
               scheduled_at=data.scheduled_at.replace(tzinfo=None),notes=data.notes,
               phone=data.phone.strip(),product_summary=data.product_summary.strip())
    db.add(d);db.flush();audit(db,user,'delivery.create',str(d.id));db.commit();await broadcast()
    return {'id':d.id}

@app.get('/api/deliveries')
def deliveries(user=Depends(authenticated),db:Session=Depends(get_db)):
    result=db.scalars(select(Delivery).order_by(Delivery.scheduled_at).limit(500)).all()
    return [{'id':d.id,'sale_id':d.sale_id,'client':d.client,'location':d.location,'scheduled_at':d.scheduled_at.isoformat(),
             'status':d.status,'notes':d.notes,'phone':d.phone,'product_summary':d.product_summary} for d in result]

@app.put('/api/deliveries/{delivery_id}')
async def update_delivery(delivery_id:int,data:DeliveryIn,user=Depends(check_csrf),db:Session=Depends(get_db)):
    delivery=db.get(Delivery,delivery_id)
    if not delivery:raise HTTPException(404,'Entrega no encontrada')
    if data.sale_id and not db.get(Sale,data.sale_id):raise HTTPException(422,'Venta no encontrada')
    delivery.client=data.client.strip()
    delivery.location=data.location.strip()
    delivery.scheduled_at=data.scheduled_at.replace(tzinfo=None)
    delivery.phone=data.phone.strip()
    delivery.product_summary=data.product_summary.strip()
    delivery.notes=data.notes
    if data.sale_id is not None:delivery.sale_id=data.sale_id
    audit(db,user,'delivery.update',str(delivery_id))
    db.commit();await broadcast()
    return {'ok':True,'id':delivery.id}

class StatusInput(BaseModel):
    status:Literal['Pendiente','Confirmado','En camino','Entregado','Cancelado']
@app.patch('/api/deliveries/{delivery_id}/status')
async def delivery_status(delivery_id:int,data:StatusInput,user=Depends(check_csrf),db:Session=Depends(get_db)):
    d=db.get(Delivery,delivery_id)
    if not d:raise HTTPException(404,'Entrega no encontrada')
    d.status=data.status;audit(db,user,'delivery.status',f'{delivery_id} {data.status}');db.commit();await broadcast()
    return {'ok':True}

class JobIn(BaseModel):
    product_id:int
    mode:Literal['plantillas','ia']='plantillas'
    count:int=Field(default=50,ge=1,le=50)

@app.post('/api/jobs',status_code=201)
async def start_job(data:JobIn,user=Depends(check_csrf),db:Session=Depends(get_db)):
    p=db.scalar(select(Product).options(selectinload(Product.photos)).where(Product.id==data.product_id))
    if not p or not p.active:raise HTTPException(404,'Producto no encontrado')
    if not p.photos:raise HTTPException(422,'Agrega al menos una fotografía real')
    if data.mode=='ia':
        if not os.getenv('OPENAI_API_KEY'):
            raise HTTPException(422,'Configura OPENAI_API_KEY antes de generar imágenes pagadas')
        if data.count>int(os.getenv('MAX_AI_IMAGES_PER_JOB','50')):
            raise HTTPException(422,'Este lote supera el límite de IA configurado')
    existing=db.scalar(select(GenerationJob).where(GenerationJob.product_id==p.id,GenerationJob.status.in_(['queued','running'])))
    if existing:raise HTTPException(409,'Ya existe un lote en proceso para ese producto')
    j=GenerationJob(product_id=p.id,mode=data.mode,target=data.count)
    db.add(j);db.flush();audit(db,user,'images.start',f'lote {j.id} producto {p.id} {data.mode} {data.count}')
    db.commit();await broadcast()
    return {'id':j.id,'status':j.status,'target':j.target}

@app.get('/api/jobs')
def jobs(user=Depends(authenticated),db:Session=Depends(get_db)):
    rows=db.scalars(select(GenerationJob).order_by(GenerationJob.id.desc()).limit(100)).all()
    return [{'id':j.id,'product_id':j.product_id,'mode':j.mode,'target':j.target,'completed':j.completed,
             'status':j.status,'error':j.error,'created_at':j.created_at.isoformat()} for j in rows]

@app.get('/api/jobs/{job_id}/images')
def job_images(job_id:int,user=Depends(authenticated),db:Session=Depends(get_db)):
    if not db.get(GenerationJob,job_id):raise HTTPException(404,'Lote no encontrado')
    images=db.scalars(select(GeneratedImage).where(GeneratedImage.job_id==job_id)).all()
    return [{'id':i.id,'url':f'/api/generated/{i.id}','approved':i.approved} for i in images]

@app.get('/api/generated/{image_id}')
def serve_generated(image_id:int,user=Depends(authenticated),db:Session=Depends(get_db)):
    image=db.get(GeneratedImage,image_id)
    if not image:raise HTTPException(404,'Imagen no encontrada')
    filename=image.filename
    db.close()
    try:return Response(storage.read(filename,'anuncios'),media_type='image/jpeg')
    except (FileNotFoundError,RuntimeError):raise HTTPException(404,'El archivo ya no está disponible')

@app.get('/api/generated/{image_id}/download')
def download_generated_jpg(image_id:int,user=Depends(authenticated),db:Session=Depends(get_db)):
    image=db.get(GeneratedImage,image_id)
    if not image:raise HTTPException(404,'Imagen no encontrada')
    filename,job_id,stored_id=image.filename,image.job_id,image.id
    db.close()
    try:content=storage.read(filename,'anuncios')
    except (FileNotFoundError,RuntimeError):raise HTTPException(404,'El archivo ya no está disponible')
    return Response(content,media_type='image/jpeg',headers={
        'Content-Disposition':f'attachment; filename="MegaCompra_{job_id}_{stored_id}.jpg"'})

@app.delete('/api/jobs/{job_id}')
async def delete_generated_job(job_id:int,user=Depends(check_csrf),db:Session=Depends(get_db)):
    """Borra SOLO anuncios generados, no fotografías originales de producto."""
    job=db.get(GenerationJob,job_id)
    if not job:raise HTTPException(404,'Lote no encontrado')
    if job.status in ('queued','running'):
        raise HTTPException(409,'Espera a que el lote termine antes de borrarlo')
    images=db.scalars(select(GeneratedImage).where(GeneratedImage.job_id==job_id)).all()
    names=[image.filename for image in images]
    # Eliminar primero los objetos remotos para no perder referencias si Storage falla.
    try:
        for name in names:await asyncio.to_thread(storage.delete,name,'anuncios')
    except (FileNotFoundError,RuntimeError) as exc:
        raise HTTPException(502,'No se pudieron borrar todas las imágenes; inténtalo otra vez') from exc
    for image in images:db.delete(image)
    db.delete(job)
    audit(db,user,'images.delete',f'lote {job_id}, {len(names)} imágenes')
    db.commit()
    await broadcast()
    return {'ok':True,'deleted':len(images)}

class ApprovedInput(BaseModel):
    approved:bool
@app.patch('/api/generated/{image_id}')
async def approve(image_id:int,data:ApprovedInput,user=Depends(check_csrf),db:Session=Depends(get_db)):
    image=db.get(GeneratedImage,image_id)
    if not image:raise HTTPException(404,'Imagen no encontrada')
    image.approved=data.approved;audit(db,user,'image.approve',str(image_id));db.commit();await broadcast()
    return {'ok':True}

@app.get('/api/jobs/{job_id}/download')
def download(job_id:int,only_approved:bool=False,user=Depends(authenticated),db:Session=Depends(get_db)):
    if not db.get(GenerationJob,job_id):raise HTTPException(404,'Lote no encontrado')
    imgs=db.scalars(select(GeneratedImage).where(GeneratedImage.job_id==job_id)).all()
    buf=io.BytesIO()
    with zipfile.ZipFile(buf,'w',zipfile.ZIP_DEFLATED) as archive:
        for idx,im in enumerate(imgs,1):
            if only_approved and not im.approved:continue
            try:raw=storage.read(im.filename,'anuncios')
            except (FileNotFoundError,RuntimeError):continue
            archive.writestr(f'MegaCompra_{idx:02d}.jpg',raw)
    buf.seek(0)
    return StreamingResponse(buf,media_type='application/zip',headers={'Content-Disposition':f'attachment; filename="MegaBot_lote_{job_id}.zip"'})

@app.get('/api/notifications')
def notifications(user=Depends(authenticated),db:Session=Depends(get_db)):
    ns=db.scalars(select(Notification).order_by(Notification.id.desc()).limit(50)).all()
    return [{'id':n.id,'message':n.message,'created_at':n.created_at.isoformat()} for n in ns]

@app.get('/api/dashboard')
def dashboard(user=Depends(authenticated),db:Session=Depends(get_db)):
    products=db.scalars(select(Product).where(Product.active==True)).all()
    branch_stocks={row.product_id:row.stock for row in db.scalars(select(BranchStock)).all()}
    sales=db.scalars(select(Sale).options(selectinload(Sale.lines)).where(Sale.status=='Confirmada')).all()
    jobs=db.scalars(select(GenerationJob)).all()

    def fresh():
        return {'stock':0,'investment':Decimal('0.00'),'sales_count':0,
                'sales_total':Decimal('0.00'),'profit_total':Decimal('0.00'),
                'pending_balance':Decimal('0.00')}
    branches={'tienda':fresh(),'lapaz':fresh()}
    for p in products:
        for key,qty in (('tienda',p.stock),('lapaz',branch_stocks.get(p.id,0))):
            branches[key]['stock']+=qty
            branches[key]['investment']+=p.purchase_cost*qty
    for sale in sales:
        dest=branches.get(sale.location,branches['tienda'])
        subtotal=sum((line.quantity*line.unit_price for line in sale.lines),Decimal('0'))
        cost=sum((line.quantity*line.unit_cost for line in sale.lines),Decimal('0'))
        total=subtotal+sale.extra_income
        profit=total-cost-sale.transport_cost-sale.other_expenses
        dest['sales_count']+=1
        dest['sales_total']+=total
        dest['profit_total']+=profit
        dest['pending_balance']+=max(total-sale.paid_amount,Decimal('0'))

    def public(d):
        return {k:round(float(v),2) if isinstance(v,Decimal) else v for k,v in d.items()}
    total={key:sum((branch[key] for branch in branches.values()),Decimal('0') if key.endswith(('total','balance')) or key=='investment' else 0) for key in branches['tienda']}
    summary=public(total)
    return {'products':len(products),**summary,
            'branches':{k:public(v) for k,v in branches.items()},
            'images':sum(job.completed for job in jobs),
            'jobs_running':sum(1 for job in jobs if job.status in ('running','queued'))}

@app.get('/api/push/config')
def push_config(user=Depends(authenticated)):
    return {'enabled':bool(os.getenv('VAPID_PUBLIC_KEY') and os.getenv('VAPID_PRIVATE_KEY')),
            'public_key':os.getenv('VAPID_PUBLIC_KEY','')}

class PushInput(BaseModel):
    endpoint:str=Field(min_length=10,max_length=1500)
    keys:dict

@app.post('/api/push/subscribe')
async def push_subscribe(data:PushInput,user=Depends(check_csrf),db:Session=Depends(get_db)):
    import json
    if not data.endpoint.startswith('https://'):
        raise HTTPException(422,'URL push no válida')
    if not {'auth','p256dh'} <= set(data.keys):
        raise HTTPException(422,'Suscripción incompleta')
    info={'endpoint':data.endpoint,'keys':{'auth':data.keys['auth'],'p256dh':data.keys['p256dh']}}
    item=db.scalar(select(PushSubscription).where(PushSubscription.endpoint==data.endpoint))
    if item:
        item.admin_id=user['id'];item.subscription_json=json.dumps(info)
    else:
        db.add(PushSubscription(admin_id=user['id'],endpoint=data.endpoint,subscription_json=json.dumps(info)))
    audit(db,user,'push.subscribe','Dispositivo autorizado')
    db.commit();return {'ok':True}

@app.get('/api/audit')
def activity(user=Depends(authenticated),db:Session=Depends(get_db)):
    rows=db.scalars(select(Audit).order_by(Audit.id.desc()).limit(80)).all()
    names={a.id:a.display_name for a in db.scalars(select(Admin)).all()}
    return [{'id':a.id,'admin':names.get(a.admin_id,'Sistema'),'action':a.action,'detail':a.detail,
             'created_at':a.created_at.isoformat()} for a in rows]

@app.websocket('/ws')
async def websocket(ws:WebSocket):
    from starlette.requests import HTTPConnection
    # Cookies are automatically carried to the websocket request.
    try:
        user=resolve(ws)
    except HTTPException:
        await ws.close(code=1008)
        return
    await ws.accept()
    socket_clients.add(ws)
    try:
        while True: await ws.receive_text()
    except (WebSocketDisconnect,RuntimeError): socket_clients.discard(ws)
