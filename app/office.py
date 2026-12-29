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


@router.get("/metrics")
def office_metrics(user=Depends(authenticated), db: Session = Depends(get_db)):
    """Estadísticas compactas y fotografías para AI Office.
    No cambia ventas, inventario, precios ni publicación. Sin servicios de IA.
    """
    from collections import defaultdict
    from datetime import datetime, timezone, timedelta
    from zoneinfo import ZoneInfo
    from .models import Sale, Photo

    tz = ZoneInfo("America/La_Paz")
    today = datetime.now(timezone.utc).astimezone(tz).date()
    sales = db.scalars(
        select(Sale).options(selectinload(Sale.lines))
        .where(Sale.status == 'Confirmada')
    ).all()

    photos = {}
    for product_id, photo_id in db.execute(
        select(Photo.product_id, Photo.id).order_by(Photo.id.asc())
    ):
        photos.setdefault(product_id, f"/api/photos/{photo_id}")

    def empty():
        return {"sales_count": 0, "sales_total": 0.0, "profit_total": 0.0,
                "pending_balance": 0.0, "top_products": []}

    periods = {key: empty() for key in ("1", "7", "30", "all")}
    top_units = {key: defaultdict(lambda: {"name": "", "units": 0, "total": 0.0})
                 for key in periods}
    seven_days = {str(today - timedelta(days=days)): 0.0 for days in range(6, -1, -1)}

    for sale in sales:
        created = sale.created_at
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        local_day = created.astimezone(tz).date()
        ago = (today - local_day).days
        subtotal = sum((line.unit_price * line.quantity for line in sale.lines), Decimal("0"))
        cost = sum((line.unit_cost * line.quantity for line in sale.lines), Decimal("0"))
        total = subtotal + sale.extra_income
        profit = total - cost - sale.transport_cost - sale.other_expenses
        balance = max(total - sale.paid_amount, Decimal("0"))
        key_day = str(local_day)
        if key_day in seven_days:
            seven_days[key_day] += float(total)

        for key, limit in (("1", 1), ("7", 7), ("30", 30), ("all", None)):
            if limit is not None and not (0 <= ago < limit):
                continue
            data = periods[key]
            data["sales_count"] += 1
            data["sales_total"] += float(total)
            data["profit_total"] += float(profit)
            data["pending_balance"] += float(balance)
            for line in sale.lines:
                product_key = line.product_id
                product = top_units[key][product_key]
                product["name"] = line.product_name
                product["units"] += line.quantity
                product["total"] += float(line.quantity * line.unit_price)

    for key, data in periods.items():
        for metric in ("sales_total", "profit_total", "pending_balance"):
            data[metric] = round(data[metric], 2)
        top = sorted(top_units[key].items(), key=lambda p: p[1]["units"], reverse=True)[:5]
        data["top_products"] = [
            {"product_id": product_id, "name": value["name"],
             "units": value["units"], "total": round(value["total"], 2),
             "photo_url": photos.get(product_id)}
            for product_id, value in top
        ]

    gallery = []
    seen = set()
    for product_id, name, photo_id in db.execute(
        select(Product.id, Product.name, Photo.id)
        .join(Photo, Photo.product_id == Product.id)
        .join(CatalogEntry, CatalogEntry.product_id == Product.id)
        .where(Product.active == True, CatalogEntry.published == True)
        .order_by(Product.id.desc(), Photo.id.asc())
        .limit(90)
    ):
        if product_id not in seen:
            gallery.append({"product_id": product_id, "name": name,
                            "photo_url": f"/api/photos/{photo_id}"})
            seen.add(product_id)
        if len(gallery) >= 8:
            break

    return {
        "periods": periods,
        "daily": [{"date": day, "total": round(total, 2)}
                  for day, total in seven_days.items()],
        "gallery": gallery,
        "images_available": len(photos),
        "mode": "datos_reales_sin_ia_de_pago",
    }


@router.get("/live-report")
def office_live_report(user=Depends(authenticated), db: Session = Depends(get_db)):
    """Un resumen compacto de actividad *registrada*. No ejecuta bots en segundo
    plano ni simula tareas de WhatsApp/Marketplace. Sin escrituras ni costos API.
    """
    from datetime import datetime, timezone, timedelta
    from zoneinfo import ZoneInfo
    from sqlalchemy import func, exists
    from .models import (Photo, Sale, Delivery, SupplierAlert, SupplierWatchAlert,
                         SupplierWatchItem, GenerationJob, Audit)

    local_now = datetime.now(ZoneInfo("America/La_Paz")).replace(tzinfo=None)
    today = local_now.date()
    tomorrow = datetime.combine(today + timedelta(days=1), datetime.min.time())
    today_start = datetime.combine(today, datetime.min.time())
    active_filter = Product.active.is_(True)

    all_products = db.scalar(select(func.count()).select_from(Product)
                             .where(active_filter)) or 0
    published = db.scalar(
        select(func.count()).select_from(Product)
        .join(CatalogEntry, CatalogEntry.product_id == Product.id)
        .where(active_filter, CatalogEntry.published.is_(True))
    ) or 0
    missing_photos = db.scalar(
        select(func.count()).select_from(Product)
        .where(active_filter, ~exists(select(Photo.id)
              .where(Photo.product_id == Product.id)))
    ) or 0
    running_jobs = db.scalar(
        select(func.count()).select_from(GenerationJob)
        .where(GenerationJob.status.in_(("queued", "running")))
    ) or 0

    confirmed_sales = db.scalar(select(func.count()).select_from(Sale)
                                .where(Sale.status == "Confirmada")) or 0
    last_sale = db.scalar(select(func.max(Sale.created_at))
                          .where(Sale.status == "Confirmada"))

    active_delivery = Delivery.status.notin_(("Cancelado", "Entregado"))
    open_deliveries = db.scalar(select(func.count()).select_from(Delivery)
                                .where(active_delivery)) or 0
    delivery_today = db.scalar(select(func.count()).select_from(Delivery)
                               .where(active_delivery,
                                      Delivery.scheduled_at >= today_start,
                                      Delivery.scheduled_at < tomorrow)) or 0
    overdue = db.scalar(select(func.count()).select_from(Delivery)
                        .where(active_delivery,
                               Delivery.scheduled_at < local_now)) or 0
    next_delivery = db.scalar(select(func.min(Delivery.scheduled_at))
                              .where(active_delivery,
                                     Delivery.scheduled_at >= local_now))

    import_alerts = db.scalar(select(func.count()).select_from(SupplierAlert)
                              .where(SupplierAlert.reviewed_at.is_(None))) or 0
    external_alerts = db.scalar(
        select(func.count()).select_from(SupplierWatchAlert)
        .where(SupplierWatchAlert.reviewed_at.is_(None))
    ) or 0
    external_items = db.scalar(select(func.count()).select_from(SupplierWatchItem)
                               .where(SupplierWatchItem.listed.is_(True))) or 0
    last_watch = db.scalar(select(func.max(SupplierWatchItem.last_seen_at)))

    actions = db.scalars(select(Audit).order_by(Audit.id.desc()).limit(10)).all()
    def clean_dt(value):
        return value.isoformat() if value is not None else None
    logs = [{
        "id": record.id,
        "action": record.action,
        "created_at": clean_dt(record.created_at),
    } for record in actions]

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mode": "lectura_de_actividad_registrada",
        "bots": {
            "publicaciones": {
                "headline": f"{max(0,all_products-published)} artículos fuera del catálogo",
                "numbers": [
                    {"label": "Productos activos", "value": all_products},
                    {"label": "Sin publicar en web", "value": max(0,all_products-published)},
                    {"label": "Sin fotografía", "value": missing_photos},
                    {"label": "Lotes de imágenes en proceso", "value": running_jobs},
                ],
                "attention": missing_photos,
                "description": ("Hay lotes de imágenes registrados en proceso."
                                if running_jobs else
                                "Prepara borradores bajo revisión; Facebook no está conectado."),
                "has_background_task": bool(running_jobs),
                "last_event": None,
            },
            "estadisticas": {
                "headline": f"{confirmed_sales} ventas confirmadas",
                "numbers": [
                    {"label": "Ventas confirmadas", "value": confirmed_sales},
                    {"label": "Última venta registrada", "value": clean_dt(last_sale)},
                ],
                "attention": 0,
                "description": "Consulta datos históricos al abrir los informes; no realiza ventas automáticamente.",
                "has_background_task": False,
                "last_event": clean_dt(last_sale),
            },
            "entregas": {
                "headline": f"{delivery_today} entregas para hoy",
                "numbers": [
                    {"label": "Entregas para hoy", "value": delivery_today},
                    {"label": "Entregas pendientes", "value": open_deliveries},
                    {"label": "Entregas atrasadas", "value": overdue},
                    {"label": "Próxima entrega", "value": clean_dt(next_delivery)},
                ],
                "attention": overdue,
                "description": "Avisos basados en las entregas guardadas; no envía mensajes automáticos.",
                "has_background_task": False,
                "last_event": clean_dt(next_delivery),
            },
            "importadora": {
                "headline": f"{import_alerts + external_alerts} cambios por revisar",
                "numbers": [
                    {"label": "Alertas de productos internos", "value": import_alerts},
                    {"label": "Alertas de catálogo externo", "value": external_alerts},
                    {"label": "Productos de proveedor importados", "value": external_items},
                    {"label": "Última lista externa", "value": clean_dt(last_watch)},
                ],
                "attention": import_alerts + external_alerts,
                "description": ("El catálogo WhatsApp no está conectado: los nuevos cambios "
                                "externos requieren una lista importada."),
                "has_background_task": False,
                "last_event": clean_dt(last_watch),
            },
        },
        "audit": logs,
    }
