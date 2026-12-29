"""MegaBot AI Office MVP. Solo prepara contenidos y respuestas; NUNCA envía
mensajes a Facebook/WhatsApp, nunca publica ni modifica precios o inventario.
Los endpoints privados respetan la sesión existente y CSRF en POST.
"""
import csv
import io
from decimal import Decimal
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from .models import Product, CatalogEntry, SessionLocal
from .security import authenticated, check_csrf

router = APIRouter(prefix="/api/office", tags=["Oficina MegaBot"])


def get_db():
    with SessionLocal() as session:
        yield session


def listing(product, entry):
    photo = product.photos[0] if product.photos else None
    published = bool(entry and entry.published)
    price = entry.price_unit if published and entry.price_unit is not None else product.sale_price
    blockers = []
    if not product.active:
        blockers.append("Producto archivado")
    if price is None or Decimal(str(price)) <= 0:
        blockers.append("Sin precio de venta")
    if not photo:
        blockers.append("Falta fotografía")
    if product.supplier_status == "agotado" or product.supplier_stock == 0:
        blockers.append("Agotado en importadora: verificar antes de ofertar")
    if product.supplier_status == "sin_revisar" and product.stock <= 0:
        blockers.append("Disponibilidad sin verificar")
    if entry and not entry.available:
        blockers.append("Catálogo marcado como no disponible")
    # Un producto ya publicado NO se añade por defecto a la cola de nuevos anuncios.
    # Tras la revisión de tarifas antiguas, estas fichas no deben recotizarse en lote.
    if published:
        blockers.append("Ya está publicado en el catálogo: revisar antes de duplicar")
    return {
        "id": product.id,
        "sku": product.sku,
        "name": product.name,
        "category": product.category,
        "description": product.description or "",
        "published": published,
        "active": bool(product.active),
        "price": float(price) if price is not None else None,
        "photo_url": f"/api/photos/{photo.id}" if photo else None,
        "photo_count": len(product.photos),
        "supplier_status": product.supplier_status,
        "supplier_stock": product.supplier_stock,
        "own_stock": product.stock,
        "ready": not blockers,
        "draftable": all(reason == "Falta fotografía" for reason in blockers),
        "blockers": blockers,
    }


def get_listing(db, product_id):
    product = db.scalar(select(Product).where(Product.id == product_id)
                        .options(selectinload(Product.photos)))
    if not product:
        raise HTTPException(404, "Producto no encontrado")
    entry = db.get(CatalogEntry, product_id)
    return listing(product, entry)


@router.get("/items")
def office_items(user=Depends(authenticated), db: Session = Depends(get_db)):
    rows = db.execute(select(Product, CatalogEntry)
                      .outerjoin(CatalogEntry, CatalogEntry.product_id == Product.id)
                      .options(selectinload(Product.photos))
                      .order_by(Product.id.desc())).all()
    items = [listing(product, entry) for product, entry in rows]
    return {
        "items": items,
        "summary": {
            "total": len(items),
            "ready": sum(row["ready"] for row in items),
            "draftable": sum(row["draftable"] for row in items),
            "needs_review": sum(not row["ready"] for row in items),
            "published": sum(row["published"] for row in items),
            "missing_photos": sum(not row["photo_count"] for row in items),
        },
        "external_connections": {
            "marketplace_personal": False,
            "messenger_pages": False,
            "whatsapp_business": False,
        },
        "mode": "preparacion_manual",
    }


def compose_ad(row):
    if not row["draftable"]:
        raise HTTPException(422, {
            "message": "No se puede preparar un anuncio sin revisar la ficha.",
            "blockers": row["blockers"],
        })
    price = f'Bs {row["price"]:.2f}'
    title = (row["name"].strip())[:78]
    details = " ".join((row["description"] or "").split())[:700]
    paragraph = details + "\n\n" if details else ""
    description = (
        f'{row["name"]}\n\n{paragraph}'
        f'Precio por unidad: {price}.\n'
        'Consulta disponibilidad actual y variantes antes de confirmar el pedido.\n'
        'Entregas en La Paz y El Alto previa coordinación; el costo depende de la zona.\n'
        f'Código de referencia: {row["sku"]}.\n'
        'MegaCompra · Consultas por mensaje.'
    )
    return {
        "sku": row["sku"],
        "title": title,
        "description": description,
        "price": row["price"],
        "photo_url": row["photo_url"],
        "publish_mode": "revision_y_publicacion_manual",
        "note": "Borrador sin publicar. Confirma precio y disponibilidad; si falta fotografía, no publiques hasta subirla.",
    }


@router.get("/ad/{product_id}")
def office_ad(product_id: int, user=Depends(authenticated), db: Session = Depends(get_db)):
    return compose_ad(get_listing(db, product_id))


class ReplyPreview(BaseModel):
    product_id: int = Field(gt=0)
    question: str = Field(min_length=1, max_length=500)


@router.post("/reply-preview")
def office_reply(data: ReplyPreview, user=Depends(check_csrf), db: Session = Depends(get_db)):
    row = get_listing(db, data.product_id)
    q = data.question.casefold()
    pieces = ["¡Hola! 😊 Gracias por escribir a MegaCompra."]
    if not row["active"]:
        pieces.append("Ese artículo ya no está activo en nuestro catálogo. Podemos ayudarte a buscar una alternativa.")
    elif (row["supplier_status"] == "agotado" or row["supplier_stock"] == 0) and row["own_stock"] <= 0:
        pieces.append(f'El modelo {row["name"]} aparece agotado actualmente. No podemos confirmar una entrega de ese producto; podemos ofrecerte alternativas.')
    else:
        pieces.append(f'Sobre {row["name"]}:')
        if ("precio" in q or "cuanto" in q or "cuánto" in q or "cuesta" in q or "bs" in q):
            if row["published"]:
                pieces.append("Estamos verificando el precio publicado para confirmarte el importe correcto.")
            elif row["price"] is not None and row["price"] > 0:
                pieces.append(f'El precio registrado es Bs {row["price"]:.2f}, sujeto a confirmación antes de la compra.')
            else:
                pieces.append("El precio se encuentra pendiente de confirmación.")
        if ("mayor" in q or "docena" in q or "caja" in q or "cantidad" in q):
            pieces.append("Podemos revisar una cotización al por mayor según las cantidades y el modelo que necesitas.")
        if ("envío" in q or "envio" in q or "entrega" in q or "donde" in q or "dónde" in q):
            pieces.append("Coordinamos entregas en La Paz y El Alto. El costo y horario dependen de la zona.")
        if row["supplier_status"] == "agotado" or row["supplier_stock"] == 0:
            pieces.append("La importadora reporta agotamiento: necesitamos verificar la disponibilidad de stock propio antes de aceptar un pedido.")
        elif row["own_stock"] > 0:
            pieces.append("Hay unidades registradas en nuestro inventario; confirmaremos el modelo y el stock antes de la entrega.")
        elif row["supplier_stock"] is not None and row["supplier_stock"] > 0:
            pieces.append("El proveedor anuncia disponibilidad, pero confirmaremos existencias antes de aceptar el pedido.")
        else:
            pieces.append("La disponibilidad debe confirmarse antes de realizar un pedido.")
        if row["published"]:
            pieces.append("Puedes consultar nuestro catálogo: https://megabot-integral-v6-pruebas.onrender.com/catalogo")
        else:
            pieces.append("La ficha todavía está en preparación y no aparece en nuestro catálogo público.")
        pieces.append("¿Qué cantidad necesitas?")
    return {
        "response": "\n\n".join(pieces),
        "channel": "vista_previa_sin_envio",
        "sent": False,
        "product_id": row["id"],
        "price_from_db": row["price"],
        "note": "Respuesta de prueba para copiar. Ningún mensaje fue enviado.",
    }


@router.get("/export.csv")
def office_export(user=Depends(authenticated), db: Session = Depends(get_db)):
    rows = db.execute(select(Product, CatalogEntry)
                      .outerjoin(CatalogEntry, CatalogEntry.product_id == Product.id)
                      .options(selectinload(Product.photos))
                      .order_by(Product.id.desc())).all()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["SKU", "Producto", "Categoria", "Precio Bs", "Titulo Facebook",
                     "Descripcion Facebook", "Estado"])
    count = 0
    for product, entry in rows:
        row = listing(product, entry)
        if not row["draftable"]:
            continue
        ad = compose_ad(row)
        writer.writerow([row["sku"], row["name"], row["category"], f'{row["price"]:.2f}',
                         ad["title"], ad["description"],
                         "BORRADOR - FALTA FOTO" if not row["ready"] else "BORRADOR LISTO - NO PUBLICADO"])
        count += 1
    buf.seek(0)
    raw = "\ufeff" + buf.getvalue()
    return StreamingResponse(iter([raw.encode("utf-8")]), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": 'attachment; filename="MegaBot_AI_Office_borradores.csv"',
                                      "X-Office-Draft-Count": str(count)})
