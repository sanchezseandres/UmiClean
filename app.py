"""
UmiClean — tienda con pago Wompi.

Estructura:
  app.py                  → servidor (precios, pagos, correos)
  public/index.html       → página principal
  public/gracias.html     → página después del pago
  public/politica.html    → plantilla de las políticas
  public/politicas/*.html → texto de cada política
  public/img/             → fotos de los productos

Variables de entorno (Railway → web → Variables):
  WOMPI_INTEGRITY_SECRET  → prod_integrity_...  (obligatoria)
  WOMPI_EVENTS_SECRET     → prod_events_...     (para el webhook)
  SMTP_PASSWORD           → contraseña de noreply@umiclean.co
"""
import os, json, time, base64, random, string, hashlib, hmac, threading, smtplib, urllib.request, urllib.error
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

from flask import Flask, render_template_string, redirect, request, jsonify, abort

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PUBLIC = os.path.join(BASE_DIR, "public")

app = Flask(__name__, static_folder=os.path.join(PUBLIC, "img"), static_url_path="/img")

# =========================
# DATOS DEL NEGOCIO
# =========================
WHATSAPP_NUMBER = "573106966593"
CITY = "Bogotá, Colombia"
SHIPPING_COST = 20000        # envío cuando el pedido no llega al mínimo
FREE_SHIPPING_MIN = 75000    # desde este subtotal el envío es gratis

# =========================
# PRECIOS — cambia aquí y se actualizan la página y el cobro
# =========================
PRODUCTOS = {
    "oxigeno": {"nombre": "Oxígeno Activo Fórmula Ultra", "precio": 25000},
    "kit":     {"nombre": "Shoe Cleaner Kit",              "precio": 25000},
    "gel":     {"nombre": "Gel Oxigenado 2L",              "precio": 25000},
    "gel4":    {"nombre": "Gel Oxigenado 4L",              "precio": 45000},
    "suavizante":  {"nombre": "Suavizante UmiClean 2L",    "precio": 20000},
    "suavizante4": {"nombre": "Suavizante UmiClean 4L",    "precio": 35000},
    "limpiatodo": {"nombre": "Limpiatodo en Pods (frasco + 5 pods)", "precio": 25000},
    "recarga":    {"nombre": "Recarga Limpiatodo (10 pods)",          "precio": 25000},
}
# Productos sin inventario: se muestran pero no se pueden comprar
AGOTADOS = {"limpiatodo", "recarga"}

# Los combos siempre tienen envío incluido
COMBOS = {
    "p1": {"nombre": "Combo Total (Oxígeno + Kit + Detergente)", "precio": 70000},
    "p2": {"nombre": "Combo Medias (Oxígeno + Gel)",             "precio": 45000},
    "p3": {"nombre": "Combo Zapatos (Kit + Gel)",                "precio": 45000},
    "p4": {"nombre": "Combo Completo (Los 3 productos)",         "precio": 65000},
}

# =========================
# WOMPI
# =========================
WOMPI_PUBLIC_KEY = os.environ.get("WOMPI_PUBLIC_KEY", "pub_prod_L0He5xTVgLMd2bWAY6r5u8PTl4m4BU0K")
WOMPI_INTEGRITY_SECRET = os.environ.get("WOMPI_INTEGRITY_SECRET", "")
WOMPI_EVENTS_SECRET = os.environ.get("WOMPI_EVENTS_SECRET", "")
GOOGLE_MAPS_KEY = os.environ.get("GOOGLE_MAPS_KEY", "")  # autocompletado de direcciones (se usa solo desde el servidor)
WOMPI_API = ("https://sandbox.wompi.co/v1" if WOMPI_PUBLIC_KEY.startswith("pub_test_")
             else "https://production.wompi.co/v1")

# =========================
# CORREO
# =========================
# Railway (plan Hobby) bloquea SMTP, así que se usa una API por HTTPS si está configurada:
#   RESEND_API_KEY  → resend.com  (recomendado)
#   BREVO_API_KEY   → brevo.com
# Si no hay ninguna, intenta SMTP con Titan (solo funciona en Railway Pro).
SMTP_SERVER = "smtp.titan.email"
SMTP_PORT = 465
SMTP_USER = "noreply@umiclean.co"
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
RESEND_API_KEY = os.environ.get("RESEND_API_KEY", "")
BREVO_API_KEY = os.environ.get("BREVO_API_KEY", "")
CORREO_ADMIN = os.environ.get("CORREO_ADMIN", SMTP_USER)  # adónde llegan los avisos y el reporte


# =========================
# UTILIDADES
# =========================
TZ = ZoneInfo("America/Bogota")


def ahora():
    """Hora de Colombia (el servidor de Railway está en UTC)."""
    return datetime.now(TZ)


def cop(n):
    """25000 -> '25.000'"""
    return f"{int(n):,}".replace(",", ".")


def leer(ruta):
    with open(os.path.join(PUBLIC, ruta), encoding="utf-8") as f:
        return f.read()


def pagina(ruta, **datos):
    return render_template_string(leer(ruta), **datos)


# =========================
# PÁGINAS
# =========================
@app.route("/")
@app.route("/productos")
@app.route("/promociones")
def index():
    productos = {k: {**v, "precio_fmt": cop(v["precio"])} for k, v in PRODUCTOS.items()}
    combos = {k: {**v, "precio_fmt": cop(v["precio"])} for k, v in COMBOS.items()}
    return pagina(
        "index.html",
        whatsapp_number=WHATSAPP_NUMBER,
        google_maps_key="1" if GOOGLE_MAPS_KEY else "",
        city=CITY,
        shipping_cost=SHIPPING_COST,
        shipping_cost_fmt=cop(SHIPPING_COST),
        envio_gratis=FREE_SHIPPING_MIN,
        envio_gratis_fmt=cop(FREE_SHIPPING_MIN),
        productos=productos,
        combos=combos,
        productos_json=json.dumps(PRODUCTOS, ensure_ascii=False),
        combos_json=json.dumps(COMBOS, ensure_ascii=False),
    )


POLITICAS = {
    "envio": "Política de envío",
    "terminos": "Términos del servicio",
    "privacidad": "Política de privacidad",
    "reembolso": "Política de reembolso",
    "contacto": "Información de contacto",
}


@app.route("/politicas/<slug>")
def politica(slug):
    if slug not in POLITICAS:
        abort(404)
    return pagina("politica.html", titulo=POLITICAS[slug], contenido=leer(f"politicas/{slug}.html"))


# =========================
# BLOG — para agregar un artículo: crea public/blog/<slug>.html y añádelo aquí
# =========================
BLOG = {
    "percarbonato": {
        "kicker": "Guía completa",
        "titulo": "Percarbonato de sodio: qué es, para qué sirve y cómo usarlo",
        "resumen": "El ingrediente detrás de los blanqueadores sin cloro. Te explicamos cómo funciona y cómo sacarle el máximo provecho en la ropa y en la casa.",
    },
    "oxigeno-activo": {
        "kicker": "Limpieza sin cloro",
        "titulo": "Oxígeno activo: para qué sirve y por qué es mejor que el cloro",
        "resumen": "Blanquea, quita manchas y elimina olores sin dañar tu ropa. Así funciona y así lo usas con los productos UmiClean.",
    },
}


@app.route("/blog")
def blog():
    lista = "".join(
        f'<a class="post" href="/blog/{slug}"><div class="kicker">{a["kicker"]}</div>'
        f'<h2>{a["titulo"]}</h2><p>{a["resumen"]}</p><span class="leer">Leer artículo →</span></a>'
        for slug, a in BLOG.items())
    return pagina("blog.html", kicker="Blog UmiClean", titulo="Aprende a limpiar mejor, sin cloro",
                  resumen="Guías prácticas sobre oxígeno activo, percarbonato y trucos para tu ropa y tu casa.",
                  contenido=f'<div class="lista">{lista}</div>', es_articulo=False)


@app.route("/blog/<slug>")
def articulo(slug):
    if slug not in BLOG:
        abort(404)
    return pagina("blog.html", **BLOG[slug], contenido=leer(f"blog/{slug}.html"), es_articulo=True)


# Links viejos
@app.route("/policies/<viejo>")
def politica_vieja(viejo):
    nuevo = {"shipping": "envio", "terms": "terminos", "privacy": "privacidad",
             "refund": "reembolso", "contact": "contacto"}.get(viejo)
    return redirect(f"/politicas/{nuevo}" if nuevo else "/", code=301)


@app.route("/pago")
def pago():
    return redirect(f"https://wa.me/{WHATSAPP_NUMBER}?text=Hola%20UmiClean%2C%20quiero%20hacer%20un%20pedido.%20%F0%9F%9B%92")


# =========================
# AUTOCOMPLETADO DE DIRECCIONES (Google Places API New, desde el servidor)
# =========================
_cache_dir = {}

@app.route("/api/direccion")
def api_direccion():
    texto = (request.args.get("s") or "").strip()[:120]
    if not GOOGLE_MAPS_KEY or len(texto) < 4:
        return jsonify(s=[])
    clave = texto.lower()
    if clave in _cache_dir:
        return jsonify(s=_cache_dir[clave])
    try:
        req = urllib.request.Request(
            "https://places.googleapis.com/v1/places:autocomplete",
            data=json.dumps({"input": texto, "includedRegionCodes": ["co"],
                             "languageCode": "es", "regionCode": "co"}).encode(),
            method="POST",
            headers={"Content-Type": "application/json", "X-Goog-Api-Key": GOOGLE_MAPS_KEY,
                     "X-Goog-FieldMask": "suggestions.placePrediction.text.text,"
                                         "suggestions.placePrediction.structuredFormat"})
        with urllib.request.urlopen(req, timeout=8) as r:
            datos = json.loads(r.read())
    except urllib.error.HTTPError as e:
        print("Autocompletado Google error", e.code, e.read()[:400].decode("utf-8", "ignore"), flush=True)
        return jsonify(s=[])
    except Exception as e:
        print("Autocompletado Google falló:", e, flush=True)
        return jsonify(s=[])
    res = []
    for sug in datos.get("suggestions", [])[:5]:
        pr = sug.get("placePrediction") or {}
        sf = pr.get("structuredFormat") or {}
        principal = (sf.get("mainText") or {}).get("text") or (pr.get("text") or {}).get("text", "")
        secundario = (sf.get("secondaryText") or {}).get("text", "")
        if principal:
            res.append({"p": principal, "s": secundario})
    if len(_cache_dir) > 500:
        _cache_dir.clear()
    _cache_dir[clave] = res
    return jsonify(s=res)


@app.route("/robots.txt")
def robots():
    txt = f"User-agent: *\nAllow: /\nDisallow: /admin\nDisallow: /wompi/\nDisallow: /gracias\n\nSitemap: {SITE_URL}/sitemap.xml\n"
    return app.response_class(txt, mimetype="text/plain")


@app.route("/sitemap.xml")
def sitemap():
    hoy = ahora().strftime("%Y-%m-%d")
    urls = ["/", "/blog"] + [f"/blog/{slug}" for slug in BLOG] + \
           [f"/politicas/{x}" for x in ("envio", "reembolso", "terminos", "privacidad", "contacto")]
    cuerpo = "".join(f"<url><loc>{SITE_URL}{u}</loc><lastmod>{hoy}</lastmod></url>" for u in urls)
    xml = f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{cuerpo}</urlset>'
    return app.response_class(xml, mimetype="application/xml")


@app.route("/health")
def health():
    return jsonify(ok=True)


# =========================
# PEDIDOS (archivo JSON simple)
# =========================
PEDIDOS_FILE = os.environ.get("PEDIDOS_FILE", os.path.join(BASE_DIR, "pedidos.json"))
_lock = threading.Lock()


def cargar_pedidos():
    try:
        with open(PEDIDOS_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def guardar_pedidos(pedidos):
    tmp = PEDIDOS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(pedidos, f, ensure_ascii=False)
    os.replace(tmp, PEDIDOS_FILE)


def calcular_pedido(items_in):
    """Recalcula el pedido con los precios del servidor (el navegador no decide cuánto se cobra)."""
    items, subtotal, tiene_combo = [], 0, False
    for it in items_in or []:
        tipo, key = str(it.get("type")), str(it.get("key"))
        catalogo = PRODUCTOS if tipo == "product" else COMBOS if tipo == "promo" else {}
        if key not in catalogo:
            raise ValueError("Producto inválido")
        if key in AGOTADOS:
            raise ValueError(f"{catalogo[key]['nombre']} está agotado")
        qty = int(it.get("qty", 1))
        if not 1 <= qty <= 50:
            raise ValueError("Cantidad inválida")
        p = catalogo[key]
        items.append({"type": tipo, "key": key, "name": p["nombre"], "price": p["precio"],
                      "qty": qty, "total": p["precio"] * qty})
        subtotal += p["precio"] * qty
        tiene_combo = tiene_combo or tipo == "promo"
    if not items:
        raise ValueError("Carrito vacío")
    envio = 0 if (tiene_combo or subtotal >= FREE_SHIPPING_MIN) else SHIPPING_COST
    return items, subtotal, envio, subtotal + envio


# =========================
# WOMPI
# =========================
def firma_integridad(referencia, centavos, moneda="COP"):
    return hashlib.sha256(f"{referencia}{centavos}{moneda}{WOMPI_INTEGRITY_SECRET}".encode()).hexdigest()


def consultar_transaccion(tx_id):
    url = f"{WOMPI_API}/transactions/{urllib.request.quote(str(tx_id))}"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {WOMPI_PUBLIC_KEY}"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode()).get("data", {})


def registrar_transaccion(tx):
    """Actualiza el pedido con el estado de Wompi. Si quedó APPROVED manda los correos (una sola vez)."""
    ref, status = tx.get("reference"), tx.get("status")
    enviar = None
    with _lock:
        pedidos = cargar_pedidos()
        p = pedidos.get(ref)
        if not p:
            return None
        if status == "APPROVED" and int(tx.get("amount_in_cents", -1)) != p["amount_in_cents"]:
            status = "MONTO_INVALIDO"
        p["status"], p["transaction_id"] = status, tx.get("id")
        if status == "APPROVED" and not p.get("correos_enviados"):
            p["correos_enviados"] = True
            p["pagado"] = ahora().isoformat(timespec="seconds")
            enviar = dict(p)
        guardar_pedidos(pedidos)
    if enviar:
        enviar_correos(enviar)
        threading.Thread(target=whatsapp_compra, args=(enviar,), daemon=True).start()
        threading.Thread(target=lambda: auto_cotizar_y_avisar(ref), daemon=True).start()
    return p


@app.route("/wompi/iniciar", methods=["POST"])
def wompi_iniciar():
    if not WOMPI_INTEGRITY_SECRET:
        return jsonify(ok=False, error="Pagos no configurados (falta WOMPI_INTEGRITY_SECRET)"), 500
    data = request.get_json(silent=True) or {}
    cliente = {k: str((data.get("cliente") or {}).get(k, "")).strip()[:200]
               for k in ("nombre", "celular", "email", "direccion", "ciudad")}
    if not all(cliente.values()):
        return jsonify(ok=False, error="Faltan datos del cliente"), 400
    try:
        items, subtotal, envio, total = calcular_pedido(data.get("items"))
    except (ValueError, TypeError) as e:
        return jsonify(ok=False, error=str(e)), 400

    ref = f"UMI-{int(time.time() * 1000)}-{''.join(random.choices(string.ascii_uppercase + string.digits, k=4))}"
    centavos = total * 100
    with _lock:
        pedidos = cargar_pedidos()
        pedidos[ref] = {"ref": ref, "cliente": cliente, "items": items, "subtotal": subtotal,
                        "envio": envio, "total": total, "amount_in_cents": centavos,
                        "status": "PENDING", "creado": ahora().isoformat(timespec="seconds")}
        guardar_pedidos(pedidos)

    return jsonify(ok=True, reference=ref, amountInCents=centavos,
                   publicKey=WOMPI_PUBLIC_KEY, signature=firma_integridad(ref, centavos))


@app.route("/wompi/eventos", methods=["POST"])
def wompi_eventos():
    """Webhook de Wompi. URL a configurar en Wompi: https://www.umiclean.co/wompi/eventos"""
    ev = request.get_json(silent=True) or {}
    try:
        sig = ev.get("signature", {})
        valores = ""
        for prop in sig.get("properties", []):
            v = ev.get("data", {})
            for parte in prop.split("."):
                v = v.get(parte, "")
            valores += str(v)
        esperado = hashlib.sha256(f"{valores}{ev.get('timestamp', '')}{WOMPI_EVENTS_SECRET}".encode()).hexdigest()
        if not WOMPI_EVENTS_SECRET or esperado.lower() != str(sig.get("checksum", "")).lower():
            return jsonify(ok=False), 401
        if ev.get("event") == "transaction.updated":
            registrar_transaccion(ev["data"]["transaction"])
    except Exception as e:
        print(f"Error webhook Wompi: {e}")
    return jsonify(ok=True)


@app.route("/gracias")
def gracias():
    tx_id = request.args.get("id", "")
    estado, ref = None, "—"
    if tx_id:
        try:
            tx = consultar_transaccion(tx_id)
            ref = tx.get("reference", "—")
            p = registrar_transaccion(tx)
            estado = p["status"] if p else tx.get("status")
        except Exception as e:
            print(f"Error consultando transacción {tx_id}: {e}")

    if estado == "APPROVED":
        icono, titulo = "✅", "¡Pago aprobado!"
        mensaje = ("💬 <strong>Próximo paso:</strong> Te enviamos la confirmación a tu correo "
                   "y te contactaremos por WhatsApp para coordinar la entrega.")
    elif estado == "PENDING":
        icono, titulo = "⏳", "Pago en proceso"
        mensaje = "Tu pago está siendo procesado. Cuando se apruebe te llegará la confirmación a tu correo."
    elif estado in ("DECLINED", "VOIDED", "ERROR", "MONTO_INVALIDO"):
        icono, titulo = "❌", "Pago no aprobado"
        mensaje = ("Tu pago no fue aprobado y no se realizó ningún cobro. "
                   "Puedes intentarlo de nuevo o escribirnos por WhatsApp.")
    else:
        icono, titulo = "ℹ️", "Estamos verificando tu pago"
        mensaje = ("No pudimos confirmar el estado del pago todavía. "
                   "Si se realizó el cobro, escríbenos por WhatsApp con tu referencia.")

    return pagina("gracias.html", order_id=ref, fecha=ahora().strftime("%d/%m/%Y · %I:%M %p"),
                  whatsapp_number=WHATSAPP_NUMBER, icono=icono, titulo=titulo, mensaje=mensaje)


# =========================
# CORREOS
# =========================
def _post_json(url, datos, headers):
    req = urllib.request.Request(url, data=json.dumps(datos).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "Accept": "application/json",
                                          "User-Agent": "UmiClean/1.0 (+https://www.umiclean.co)", **headers})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status
    except urllib.error.HTTPError as e:
        cuerpo = e.read()[:400].decode("utf-8", "replace")
        raise RuntimeError(f"HTTP {e.code} de {url.split('/')[2]}: {cuerpo}") from None


def _enviar_ahora(para, asunto, html, adjuntos=None):
    remitente = f"UmiClean (No responder) <{SMTP_USER}>"
    if RESEND_API_KEY:
        _post_json("https://api.resend.com/emails",
                   {"from": remitente, "to": [para], "subject": asunto, "html": html,
                    **({"attachments": [{"filename": n, "content": base64.b64encode(b).decode()} for n, b in adjuntos]} if adjuntos else {})},
                   {"Authorization": f"Bearer {RESEND_API_KEY}"})
    elif BREVO_API_KEY:
        _post_json("https://api.brevo.com/v3/smtp/email",
                   {"sender": {"name": "UmiClean", "email": SMTP_USER}, "to": [{"email": para}],
                    "subject": asunto, "htmlContent": html},
                   {"api-key": BREVO_API_KEY})
    elif SMTP_PASSWORD:
        msg = MIMEMultipart("alternative")
        msg["Subject"], msg["From"], msg["To"] = asunto, remitente, para
        msg.attach(MIMEText(html, "html"))
        with smtplib.SMTP_SSL(SMTP_SERVER, SMTP_PORT, timeout=20) as s:
            s.login(SMTP_USER, SMTP_PASSWORD)
            s.sendmail(SMTP_USER, para, msg.as_string())
    else:
        print("Correo no configurado (falta RESEND_API_KEY): no se envió", asunto)
        return
    print(f"Correo enviado a {para}: {asunto}")


def enviar_correo(para, asunto, html, adjuntos=None):
    """Envía en segundo plano: nunca deja colgada la página del cliente."""
    def tarea():
        try:
            _enviar_ahora(para, asunto, html, adjuntos)
        except Exception as e:
            print(f"Error enviando correo a {para}: {e}")
    threading.Thread(target=tarea, daemon=True).start()


def tabla_items(items):
    filas = "".join(
        f"<tr><td style='padding:8px;border-bottom:1px solid #eee'>{it['name']}</td>"
        f"<td style='padding:8px;border-bottom:1px solid #eee;text-align:right'>x{it['qty']}</td>"
        f"<td style='padding:8px;border-bottom:1px solid #eee;text-align:right'>${cop(it['total'])} COP</td></tr>"
        for it in items)
    return ("<table style='width:100%;border-collapse:collapse;margin:16px 0'>"
            "<thead><tr style='background:#0d2b52;color:white'>"
            "<th style='padding:10px;text-align:left'>Producto</th>"
            "<th style='padding:10px;text-align:right'>Cant.</th>"
            "<th style='padding:10px;text-align:right'>Valor</th></tr></thead>"
            f"<tbody>{filas}</tbody></table>")


def enviar_correos(p):
    c, ref = p["cliente"], p["ref"]
    envio = "GRATIS" if p["envio"] == 0 else f"${cop(p['envio'])} COP"
    fecha = ahora().strftime("%d/%m/%Y %I:%M %p")

    # 1. Al cliente
    enviar_correo(c["email"], f"✅ ¡Gracias por tu compra en UmiClean! Pedido #{ref}", f"""
    <div style="font-family:Arial,sans-serif;max-width:600px;margin:0 auto;color:#333">
      <div style="background:#0d2b52;padding:32px;text-align:center;border-radius:12px 12px 0 0">
        <h1 style="color:white;margin:0">UmiClean</h1>
        <p style="color:#00c9a7;margin:8px 0 0">Oxígeno Activo · Sin Cloro</p>
      </div>
      <div style="background:#f7f9fc;padding:32px;border-radius:0 0 12px 12px">
        <h2 style="color:#0d2b52;margin-top:0">¡Gracias por comprar, {c['nombre']}! 🎉</h2>
        <p>Recibimos tu pago y ya estamos preparando tu pedido.</p>
        <div style="background:#e8f8f4;border-left:4px solid #00c9a7;border-radius:0 10px 10px 0;padding:16px 18px;margin:20px 0">
          <p style="margin:0 0 6px;color:#0d2b52"><b>🚚 Tu pedido se enviará a:</b></p>
          <p style="margin:0 0 10px">{c['direccion']}, {c['ciudad']}</p>
          <p style="margin:0;color:#0d2b52"><b>📦 Te estará llegando en máximo 2 a 3 días hábiles.</b></p>
        </div>
        <p style="color:#888;font-size:.85rem">Número de pedido <b style="color:#0d2b52">#{ref}</b> · {fecha}</p>
        {tabla_items(p['items'])}
        <p style="color:#0d2b52"><b>Envío:</b> {envio}<br><b>TOTAL PAGADO: ${cop(p['total'])} COP</b></p>
        <p style="font-size:.9rem;color:#555">¿Alguna duda? Escríbenos por WhatsApp al
          <a href="https://wa.me/{WHATSAPP_NUMBER}" style="color:#1a56a0;font-weight:bold">+57 310 696 6593</a>.</p>
        <p style="text-align:center;color:#888;font-size:.8rem;margin-top:24px">Este es un correo automático, por favor no lo respondas.<br>UmiClean · {CITY} · umiclean.co</p>
      </div>
    </div>""")

    # 2. A UmiClean (apagado: el aviso llega con la cotización de Mipaquete). AVISO_PEDIDO=1 lo vuelve a prender.
    if os.environ.get("AVISO_PEDIDO", "0") != "1":
        return
    wa = (f"https://wa.me/57{c['celular']}?text=" +
          urllib.request.quote(f"Hola {c['nombre']}, tu pedido UmiClean #{ref} fue confirmado y está en camino 🚚 ¡Gracias por tu compra!"))
    enviar_correo(CORREO_ADMIN, f"🛒 Nuevo pedido #{ref} — {c['nombre']} — ${cop(p['total'])} COP", f"""
    <div style="font-family:Arial,sans-serif;max-width:600px;margin:0 auto;padding:32px;border:2px solid #0d2b52;border-radius:12px">
      <h2 style="color:#0d2b52">🛒 Nuevo pedido PAGADO</h2>
      <p>Referencia: <b>{ref}</b> · {fecha} · Wompi: {p.get('transaction_id', '')}</p>
      <p>👤 {c['nombre']}<br>📱 {c['celular']}<br>✉️ {c['email']}<br>📍 {c['direccion']}, {c['ciudad']}</p>
      {tabla_items(p['items'])}
      <p style="font-size:1.1rem;color:#0d2b52"><b>TOTAL: ${cop(p['total'])} COP</b> · Envío: {envio}</p>
      <a href="{wa}" style="display:inline-block;background:#25d366;color:white;padding:14px 24px;border-radius:999px;font-weight:700;text-decoration:none">💬 Escribirle por WhatsApp</a>
      <a href="{SITE_URL}/admin/pedidos?k={firma_admin('panel')}" style="display:inline-block;background:#0d2b52;color:white;padding:14px 24px;border-radius:999px;font-weight:700;text-decoration:none;margin-left:8px">📦 Cotizar envío</a>
    </div>""")


# =========================
# REPORTE DIARIO 9:00 PM — pedidos pagados pendientes por enviar
# =========================
HORA_REPORTE = 21  # 9 p. m. hora Colombia
# Clave para los botones "Marcar como enviado" del correo
ADMIN_KEY = os.environ.get("ADMIN_KEY") or WOMPI_INTEGRITY_SECRET
REPORTE_FILE = os.path.join(os.path.dirname(PEDIDOS_FILE) or ".", "ultimo_reporte.txt")
SITE_URL = os.environ.get("SITE_URL", "https://www.umiclean.co")


def firma_admin(texto):
    return hmac.new(ADMIN_KEY.encode(), texto.encode(), hashlib.sha256).hexdigest()[:24]


def pendientes_por_enviar():
    pedidos = cargar_pedidos()
    lista = [p for p in pedidos.values() if p.get("status") == "APPROVED" and not p.get("enviado")]
    return sorted(lista, key=lambda p: p.get("pagado") or p.get("creado", ""))


def enviar_reporte_diario():
    lista = pendientes_por_enviar()
    hoy = ahora().strftime("%d/%m/%Y")
    total = sum(p["total"] for p in lista)

    if not lista:
        cuerpo = """<div style="background:#e8f8f4;border-radius:12px;padding:28px;text-align:center">
          <p style="font-size:1.1rem;margin:0;color:#0d2b52"><b>✅ No hay pedidos pendientes por enviar.</b></p>
          <p style="margin:8px 0 0;color:#555">Todo está al día.</p></div>"""
    else:
        bloques = []
        for i, p in enumerate(lista, 1):
            c = p["cliente"]
            pagado = (p.get("pagado") or p.get("creado", ""))[:16].replace("T", " ")
            prods = "<br>".join(f"• {it['name']} x{it['qty']}" for it in p["items"])
            link = f"{SITE_URL}/admin/enviado/{p['ref']}?k={firma_admin(p['ref'])}"
            wa = f"https://wa.me/57{c['celular']}"
            bloques.append(f"""
            <div style="border:1px solid #d9e2ef;border-radius:12px;padding:18px 20px;margin:0 0 14px;background:white">
              <p style="margin:0 0 8px;color:#0d2b52;font-size:1.05rem"><b>{i}. {c['nombre']}</b>
                <span style="color:#888;font-size:.85rem;font-weight:normal"> · #{p['ref']} · pagado {pagado}</span></p>
              <p style="margin:0 0 4px">📍 <b>{c['direccion']}, {c['ciudad']}</b></p>
              <p style="margin:0 0 4px">📱 <a href="{wa}" style="color:#1a56a0">{c['celular']}</a> · ✉️ {c['email']}</p>
              <p style="margin:8px 0;color:#333">{prods}</p>
              <p style="margin:0 0 12px;color:#0d2b52"><b>${cop(p['total'])} COP</b>
                · Envío: {"GRATIS" if p['envio'] == 0 else "$" + cop(p['envio'])}</p>
              <a href="{link}" style="display:inline-block;background:#00c9a7;color:#0d2b52;padding:10px 18px;border-radius:999px;font-weight:bold;text-decoration:none">✅ Marcar como enviado</a>
            </div>""")
        cuerpo = "".join(bloques)

    html = f"""
    <div style="font-family:Arial,sans-serif;max-width:640px;margin:0 auto;background:#f7f9fc;padding:24px;border-radius:12px;color:#333">
      <h2 style="color:#0d2b52;margin:0 0 4px">📦 Pedidos por enviar — {hoy}</h2>
      <p style="margin:0 0 20px;color:#555">{len(lista)} pedido(s) pagado(s) pendiente(s) · Total ${cop(total)} COP</p>
      {cuerpo}
      <p><a href="{SITE_URL}/admin/pedidos?k={firma_admin('panel')}" style="display:inline-block;background:#0d2b52;color:white;padding:12px 22px;border-radius:999px;font-weight:bold;text-decoration:none">📦 Abrir panel de pedidos y envíos</a></p>
      <p style="color:#888;font-size:.8rem;margin-top:20px">Cuando despaches un pedido, dale "Marcar como enviado" y no vuelve a salir en este correo.</p>
    </div>"""
    enviar_correo(CORREO_ADMIN, f"📦 UmiClean — {len(lista)} pedido(s) por enviar · {hoy}", html)


@app.route("/admin/enviado/<ref>")
def marcar_enviado(ref):
    if not hmac.compare_digest(request.args.get("k", ""), firma_admin(ref)):
        abort(403)
    with _lock:
        pedidos = cargar_pedidos()
        p = pedidos.get(ref)
        if not p:
            abort(404)
        p["enviado"] = ahora().isoformat(timespec="seconds")
        guardar_pedidos(pedidos)
    return (f"<div style='font-family:Arial;max-width:480px;margin:80px auto;text-align:center'>"
            f"<h2 style='color:#0d2b52'>✅ Pedido #{ref} marcado como enviado</h2>"
            f"<p>{p['cliente']['nombre']} · {p['cliente']['direccion']}, {p['cliente']['ciudad']}</p>"
            f"<p style='color:#888'>Ya no aparecerá en el reporte de las 9 p. m.</p></div>")


# =========================
# AVISO POR TELEGRAM + COTIZACIÓN AUTOMÁTICA
# =========================
# WhatsApp al cliente (Bird). Se activa cuando el número de UmiClean esté conectado en Bird.
BIRD_API_KEY = os.environ.get("BIRD_API_KEY", "")
BIRD_HOST = os.environ.get("BIRD_HOST", "us1.platform.bird.com")
BIRD_FROM = os.environ.get("BIRD_FROM", "+573106966593")
BIRD_TPL_COMPRA = os.environ.get("BIRD_TPL_COMPRA", "compra_confirmada")
BIRD_LANG = os.environ.get("BIRD_LANG", "es-CO")


def whatsapp_compra(p):
    """Mensaje de 'gracias por comprarnos' al celular del cliente."""
    if not BIRD_API_KEY:
        return
    c = p["cliente"]
    cel = "".join(ch for ch in c.get("celular", "") if ch.isdigit())
    if len(cel) == 10:
        cel = "57" + cel
    if len(cel) < 11:
        print(f"WhatsApp compra: celular inválido {c.get('celular')}", flush=True)
        return
    nombre = (c.get("nombre", "").split() or ["cliente"])[0].title()
    try:
        _post_json(f"https://{BIRD_HOST}/v1/whatsapp/messages",
                   {"from": BIRD_FROM, "to": "+" + cel,
                    "template": {"slug": BIRD_TPL_COMPRA, "language": BIRD_LANG,
                                 "parameters": {"nombre": nombre, "pedido": p["ref"]}}},
                   {"Authorization": f"Bearer {BIRD_API_KEY}", "Idempotency-Key": f"compra-{p['ref']}"})
        print(f"WhatsApp compra enviado {p['ref']}", flush=True)
    except urllib.error.HTTPError as e:
        print(f"WhatsApp compra error {e.code} {e.read()[:300]!r}", flush=True)
    except Exception as e:
        print(f"WhatsApp compra falló: {e}", flush=True)


TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")


def enviar_telegram(texto, botones=None):
    if not (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID):
        print("Telegram no configurado:", texto[:80])
        return
    body = {"chat_id": TELEGRAM_CHAT_ID, "text": texto, "parse_mode": "HTML", "disable_web_page_preview": True}
    if botones:
        body["reply_markup"] = {"inline_keyboard": [[{"text": t, "url": u}] for t, u in botones]}
    try:
        _post_json(f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage", body, {})
    except Exception as e:
        print(f"Error enviando Telegram: {e}")


def recomendada(opciones):
    """La más barata con entrega a domicilio; si no hay, la más barata."""
    dom = [o for o in opciones if not o.get("solo_oficina")]
    return (dom or opciones or [None])[0]


def auto_cotizar_y_avisar(ref):
    import mipaquete as mp
    p = cargar_pedidos().get(ref)
    if not p:
        return
    c = p["cliente"]
    panel = f"{SITE_URL}/admin/pedidos?k={firma_admin('panel')}"
    cab = (f"🛒 <b>Nuevo pedido pagado</b> #{ref}\n👤 {c['nombre']} · {c['celular']}\n📍 {c['direccion']}, {c['ciudad']}\n"
           + "\n".join(f"• {it['qty']} × {it['name']}" for it in p["items"])
           + f"\n💰 Total pagado: ${cop(p['total'])}")
    cfg = mp.cargar_config(PEDIDOS_FILE)
    try:
        if not cfg.get("apikey"):
            raise RuntimeError("Mipaquete no está conectado")
        dane, _ = mp.buscar_dane(cfg["apikey"], c["ciudad"])
        if not dane:
            raise RuntimeError(f"no reconocí la ciudad '{c['ciudad']}'")
        opciones = mp.cotizar(cfg["apikey"], cfg.get("origen_dane", "11001000"), dane, p["items"], p["subtotal"])
        rec = recomendada(opciones)
        if not rec:
            raise RuntimeError("ninguna transportadora cubre esa ruta")
        _guardar_campos(ref, envio_dane=dane, envio_cotizacion=opciones, envio_cotizado=ahora().isoformat(timespec="minutes"))
        firma = firma_admin(f"aprobar:{ref}:{rec['empresa_id']}")
        aprobar = f"{SITE_URL}/admin/aprobar/{ref}?e={rec['empresa_id']}&k={firma}"
        enviar_telegram(cab + f"\n\n🚚 Por Mipaquete con <b>{rec['empresa']}</b> vale <b>${cop(rec['costo'])}</b> (~{rec['horas']} h).\n¿Lo apruebas?",
                        [(f"✅ Aprobar {rec['empresa']} ${cop(rec['costo'])}", aprobar), ("📦 Ver otras opciones", panel)])
        otras = sorted([o for o in opciones if o["empresa_id"] != rec["empresa_id"]], key=lambda o: o["costo"])[:3]
        filas = "".join(
            f"<tr><td style='padding:8px 6px'>{esc(o['empresa'])}</td><td style='padding:8px 6px'>${cop(o['costo'])}</td>"
            f"<td style='padding:8px 6px'>~{o['horas']} h</td><td style='padding:8px 6px'><a href='{SITE_URL}/admin/aprobar/{ref}?e={o['empresa_id']}&k={firma_admin('aprobar:' + ref + ':' + str(o['empresa_id']))}' "
            f"style='color:#1a56a0;font-weight:bold'>Elegir esta</a></td></tr>" for o in otras)
        correo_aviso(f"🚚 ¿Apruebas el envío? #{ref} — {rec['empresa']} ${cop(rec['costo'])}", cab, f"""
          <div style="background:#e8f8f4;border-left:4px solid #00c9a7;border-radius:0 10px 10px 0;padding:16px 18px;margin:18px 0">
            <p style="margin:0;font-size:1.05rem;color:#0d2b52">Por Mipaquete con <b>{esc(rec['empresa'])}</b> vale <b>${cop(rec['costo'])}</b> (~{rec['horas']} h).</p>
          </div>
          <p style="text-align:center;margin:22px 0"><a href="{aprobar}" style="background:#16a34a;color:white;padding:14px 26px;border-radius:10px;text-decoration:none;font-weight:bold;font-size:1.05rem">✅ Aprobar envío ${cop(rec['costo'])}</a></p>
          {"<p style='color:#0d2b52;margin-bottom:4px'><b>Otras opciones:</b></p><table style='width:100%;border-collapse:collapse;font-size:.92rem'>" + filas + "</table>" if filas else ""}
          <p style="font-size:.85rem;color:#888;margin-top:18px">Si no quieres enviarlo por Mipaquete, ignora este correo. Al tocar Aprobar te pide confirmar antes de pagar.</p>
          <p style="font-size:.85rem"><a href="{panel}" style="color:#1a56a0">Abrir panel de pedidos</a></p>""")
    except Exception as e:
        enviar_telegram(cab + f"\n\n⚠️ No pude cotizar automático: {e}.", [("📦 Abrir panel", panel)])
        correo_aviso(f"⚠️ Pedido #{ref}: no pude cotizar el envío", cab,
                     f"<p style='color:#b3261e'><b>No pude cotizar automático:</b> {esc(str(e))}.</p>"
                     f"<p><a href='{panel}' style='color:#1a56a0;font-weight:bold'>Abrir panel de pedidos</a></p>")


def correo_aviso(asunto, cab_html, cuerpo_html, adjuntos=None):
    """Aviso a CORREO_ADMIN (reemplaza/acompaña a Telegram)."""
    cab = cab_html.replace("\n", "<br>")
    enviar_correo(CORREO_ADMIN, asunto, f"""
    <div style="font-family:Arial,sans-serif;max-width:600px;margin:0 auto;color:#333">
      <div style="background:#0d2b52;padding:20px 24px;border-radius:12px 12px 0 0"><h2 style="color:white;margin:0">UmiClean · Envíos</h2></div>
      <div style="background:#f7f9fc;padding:24px;border-radius:0 0 12px 12px">
        <p style="line-height:1.6;margin-top:0">{cab}</p>{cuerpo_html}
      </div>
    </div>""", adjuntos)


def _guardar_campos(ref, **campos):
    with _lock:
        pedidos = cargar_pedidos()
        if ref in pedidos:
            pedidos[ref].update(campos)
            guardar_pedidos(pedidos)


@app.route("/admin/aprobar/<ref>", methods=["GET", "POST"])
def aprobar_envio(ref):
    import mipaquete as mp
    emp = request.values.get("e", "")
    if not hmac.compare_digest(request.values.get("k", ""), firma_admin(f"aprobar:{ref}:{emp}")):
        abort(403)
    p = cargar_pedidos().get(ref) or abort(404)
    opt = next((o for o in p.get("envio_cotizacion", []) if o["empresa_id"] == emp), None) or abort(404)
    caja = "font-family:Inter,Arial;max-width:460px;margin:60px auto;padding:0 16px;text-align:center"
    if p.get("mp_code"):
        return f"<div style='{caja}'><h2>✅ Ya está aprobado</h2><p>{p.get('envio_empresa')} · código Mipaquete {p['mp_code']}</p></div>"
    if request.method == "GET":
        return (f"<!doctype html><meta name='viewport' content='width=device-width,initial-scale=1'><div style='{caja}'>"
                f"<h2 style='color:#0d2b52'>¿Aprobar envío?</h2><p><b>{p['cliente']['nombre']}</b><br>{p['cliente']['direccion']}, {p['cliente']['ciudad']}</p>"
                f"<p style='font-size:1.3rem'>{opt['empresa']} · <b>${cop(opt['costo'])}</b></p><p style='color:#64748b'>Se paga con tu saldo de Mipaquete y se genera la guía.</p>"
                f"<form method='post'><input type='hidden' name='e' value='{emp}'><input type='hidden' name='k' value='{request.values.get('k')}'>"
                f"<button style='background:#00a88b;color:white;border:0;border-radius:999px;padding:14px 28px;font-size:1rem;font-weight:700'>✅ Sí, aprobar y generar guía</button></form></div>")
    cfg = mp.cargar_config(PEDIDOS_FILE)
    try:
        if not cfg.get("remitente", {}).get("direccion"):
            raise RuntimeError("faltan los datos de despacho en el panel")
        code, _ = mp.crear_guia(cfg["apikey"], cfg, p, emp, p["envio_dane"])
    except Exception as e:
        return f"<div style='{caja}'><h2>⚠️ No se pudo generar la guía</h2><p>{e}</p><p><a href='{SITE_URL}/admin/pedidos?k={firma_admin('panel')}'>Abrir panel</a></p></div>", 500
    _guardar_campos(ref, mp_code=code, envio_empresa=opt["empresa"], envio_costo=opt["costo"], enviado=ahora().isoformat(timespec="seconds"))
    enviar_telegram(f"✅ Guía generada #{ref} · {opt['empresa']} ${cop(opt['costo'])} · código Mipaquete {code}")
    threading.Thread(target=enviar_guia_pdf, args=(ref,), daemon=True).start()
    return f"<div style='{caja}'><h2 style='color:#047857'>✅ Envío aprobado</h2><p>{opt['empresa']} · ${cop(opt['costo'])}<br>Código Mipaquete <b>{code}</b></p><p style='color:#64748b'>En unos minutos te llega a tu correo la guía en PDF lista para imprimir.</p></div>"


def enviar_guia_pdf(ref, intentos=20, espera=60):
    """Espera a que Mipaquete genere la guía y la manda en PDF a CORREO_ADMIN, lista para imprimir."""
    import mipaquete as mp
    datos, error = {}, ""
    for i in range(intentos):
        time.sleep(espera if i else 20)
        p = cargar_pedidos().get(ref) or {}
        cfg = mp.cargar_config(PEDIDOS_FILE)
        try:
            datos = mp.datos_guia(cfg.get("apikey"), p.get("mp_code"))
            if datos["pdfs"]:
                break
        except Exception as e:
            error = str(e)
    p = cargar_pedidos().get(ref) or {}
    c = p.get("cliente", {})
    pdfs = datos.get("pdfs", [])
    adjuntos = []
    for n, url in enumerate(pdfs, 1):
        try:
            nombre = url.rsplit("/", 1)[-1].split("?")[0] or f"guia-{n}.pdf"
            adjuntos.append((f"{ref}-{nombre}", mp.descargar(url)))
        except Exception as e:
            print(f"No pude descargar {url}: {e}", flush=True)
    _guardar_campos(ref, guia_pdfs=pdfs, guia_numero=datos.get("guia", ""), guia_recoleccion=datos.get("recoleccion", ""))
    cab = (f"<b>Pedido #{esc(ref)}</b><br>👤 {esc(c.get('nombre',''))} · {esc(c.get('celular',''))}<br>"
           f"📍 {esc(c.get('direccion',''))}, {esc(c.get('ciudad',''))}<br>"
           + "<br>".join(f"• {it['qty']} × {esc(it['name'])}" for it in p.get("items", [])))
    if pdfs:
        links = "".join(f"<li><a href='{esc(u)}' style='color:#1a56a0'>{esc(u.rsplit('/',1)[-1])}</a></li>" for u in pdfs)
        cuerpo = (f"<div style='background:#e8f8f4;border-left:4px solid #00c9a7;padding:14px 16px;border-radius:0 10px 10px 0;margin:16px 0'>"
                  f"🚚 <b>{esc(str(p.get('envio_empresa','')))}</b> · Guía <b>{esc(str(datos.get('guia','')))}</b>"
                  + (f" · Recolección {esc(str(datos.get('recoleccion','')))}" if datos.get("recoleccion") else "") + "</div>"
                  f"<p><b>🖨️ Imprime los PDF adjuntos</b> y pega la guía en la caja.</p>"
                  f"<p style='font-size:.85rem;color:#666'>Si no ves los adjuntos, descárgalos aquí:</p><ul>{links}</ul>")
        asunto = f"🖨️ Guía lista para imprimir · #{ref} · {c.get('nombre','')} · {c.get('ciudad','')}"
    else:
        cuerpo = (f"<p>⏳ Mipaquete todavía no entregó el PDF de la guía (código Mipaquete <b>{esc(str(p.get('mp_code','')))}</b>).</p>"
                  f"<p>Descárgala en <a href='https://app.mipaquete.com' style='color:#1a56a0'>app.mipaquete.com</a> › Mis envíos.</p>"
                  + (f"<p style='color:#888;font-size:.8rem'>{esc(error[:200])}</p>" if error else ""))
        asunto = f"⏳ Guía #{ref}: descárgala en Mipaquete"
    correo_aviso(asunto, cab, cuerpo, adjuntos)
    if os.environ.get("AVISO_ENVIO_CLIENTE", "0") == "1" and datos.get("guia") and c.get("email"):
        aviso_envio_cliente(p, datos)  # apagado: al cliente solo le llega el correo de compra


def aviso_envio_cliente(p, datos):
    """Al cliente: su pedido ya salió, con transportadora y número de guía."""
    c = p["cliente"]
    enviar_correo(c["email"], f"🚚 ¡Tu pedido UmiClean va en camino! Guía {datos['guia']}", f"""
    <div style="font-family:Arial,sans-serif;max-width:600px;margin:0 auto;color:#333">
      <div style="background:#0d2b52;padding:28px;text-align:center;border-radius:12px 12px 0 0">
        <h1 style="color:white;margin:0">UmiClean</h1>
      </div>
      <div style="background:#f7f9fc;padding:28px;border-radius:0 0 12px 12px">
        <h2 style="color:#0d2b52;margin-top:0">¡{esc(c['nombre'].split()[0].title())}, tu pedido ya salió! 🎉</h2>
        <div style="background:#e8f8f4;border-left:4px solid #00c9a7;border-radius:0 10px 10px 0;padding:16px 18px;margin:18px 0">
          <p style="margin:0 0 6px"><b>🚚 Transportadora:</b> {esc(str(p.get('envio_empresa','')))}</p>
          <p style="margin:0 0 6px"><b>📦 Número de guía:</b> {esc(str(datos['guia']))}</p>
          <p style="margin:0"><b>📍 Destino:</b> {esc(c['direccion'])}, {esc(c['ciudad'])}</p>
        </div>
        <p>Te llegará en máximo 2 a 3 días hábiles. Con el número de guía puedes rastrearlo en la página de la transportadora.</p>
        <p style="font-size:.9rem;color:#555">¿Dudas? Escríbenos por WhatsApp al
          <a href="https://wa.me/{WHATSAPP_NUMBER}" style="color:#1a56a0;font-weight:bold">+57 310 696 6593</a>.</p>
        <p style="text-align:center;color:#888;font-size:.8rem;margin-top:24px">Este es un correo automático, por favor no lo respondas.<br>UmiClean · {CITY} · umiclean.co</p>
      </div>
    </div>""")


# =========================
# PANEL DE PEDIDOS + MIPAQUETE
# =========================
import mipaquete as mp
from html import escape as esc


def _token_panel():
    return firma_admin("panel")


def _check_panel():
    k = request.values.get("k", "")
    if hmac.compare_digest(k, _token_panel()) or _sesion_admin():
        return _token_panel()
    abort(403)


# ---------- Entrada con contraseña: umiclean.co/admin ----------
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
_intentos_login = {}


def _sesion_admin():
    return hmac.compare_digest(request.cookies.get("umi_admin", ""), firma_admin("sesion-admin"))


@app.route("/admin", methods=["GET", "POST"])
def admin_login():
    if _sesion_admin():
        return redirect(f"/admin/pedidos?k={_token_panel()}")
    err = ""
    if request.method == "POST":
        ip = (request.headers.get("X-Forwarded-For", request.remote_addr or "?").split(",")[0]).strip()
        ahora_ts = time.time()
        recientes = [t for t in _intentos_login.get(ip, []) if ahora_ts - t < 900]
        if len(recientes) >= 8:
            err = "Demasiados intentos. Espera 15 minutos."
        elif ADMIN_PASSWORD and hmac.compare_digest(request.form.get("clave", ""), ADMIN_PASSWORD):
            r = redirect(f"/admin/pedidos?k={_token_panel()}")
            r.set_cookie("umi_admin", firma_admin("sesion-admin"), max_age=30 * 86400, httponly=True, secure=True, samesite="Lax")
            _intentos_login.pop(ip, None)
            return r
        else:
            _intentos_login[ip] = recientes + [ahora_ts]
            err = "Contraseña incorrecta." if ADMIN_PASSWORD else "Falta configurar ADMIN_PASSWORD en Railway."
    return f"""<!doctype html><html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Admin · UmiClean</title><meta name="robots" content="noindex"></head>
<body style="margin:0;font-family:Inter,Arial,sans-serif;background:#f1f5fb;display:flex;min-height:100vh;align-items:center;justify-content:center">
<form method="post" style="background:white;padding:34px;border-radius:20px;box-shadow:0 20px 50px rgba(13,43,82,.12);width:100%;max-width:340px;margin:16px">
<h1 style="margin:0 0 6px;color:#0d2b52;font-size:1.5rem">● UmiClean</h1><p style="margin:0 0 22px;color:#5a6d84">Panel de pedidos y envíos</p>
<input name="clave" type="password" placeholder="Contraseña" autofocus required style="width:100%;box-sizing:border-box;padding:14px;border:2px solid #e2e8f0;border-radius:12px;font-size:1rem">
{"<p style='color:#b3261e;margin:10px 0 0'>" + esc(err) + "</p>" if err else ""}
<button style="width:100%;margin-top:16px;padding:14px;background:#0d2b52;color:white;border:0;border-radius:12px;font-weight:700;font-size:1rem;cursor:pointer">Entrar</button>
</form></body></html>"""


@app.route("/admin/salir")
def admin_salir():
    r = redirect("/admin")
    r.delete_cookie("umi_admin")
    return r


def _actualizar_pedido(ref, **campos):
    with _lock:
        pedidos = cargar_pedidos()
        p = pedidos.get(ref)
        if not p:
            abort(404)
        p.update(campos)
        guardar_pedidos(pedidos)
        return p


PANEL_CSS = """<style>
body{font-family:Inter,Arial,sans-serif;background:#f4f7fb;color:#1e293b;margin:0}
.w{max-width:920px;margin:0 auto;padding:24px 16px 60px}
h1{color:#0d2b52;font-size:1.5rem;margin:0 0 4px}h2{color:#0d2b52;font-size:1.1rem;margin:0 0 10px}
.c{background:#fff;border:1px solid #dbe3ee;border-radius:14px;padding:18px 20px;margin:14px 0}
.m{color:#64748b;font-size:.85rem}.ok{color:#047857;font-weight:700}.err{background:#fef2f2;color:#991b1b;border-radius:10px;padding:10px 14px}
.msg{background:#ecfdf5;color:#065f46;border-radius:10px;padding:10px 14px}
input,select{padding:9px 11px;border:1.5px solid #cbd5e1;border-radius:9px;font:inherit;width:100%;box-sizing:border-box}
label{font-size:.8rem;font-weight:700;color:#334155;display:block;margin:8px 0 3px}
button{background:#0d2b52;color:#fff;border:0;border-radius:999px;padding:10px 18px;font-weight:700;cursor:pointer;font:inherit}
button.v{background:#00a88b}.g{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:10px}
table{width:100%;border-collapse:collapse;font-size:.9rem}td,th{padding:8px;border-bottom:1px solid #e2e8f0;text-align:left}
.row{display:flex;gap:10px;flex-wrap:wrap;align-items:end}
</style>"""


@app.route("/admin/pedidos", methods=["GET", "POST"])
def panel_pedidos():
    k = _check_panel()
    cfg = mp.cargar_config(PEDIDOS_FILE)
    msg = err = ""
    accion = request.form.get("accion")
    try:
        if accion == "conectar":
            cfg["apikey"] = mp.generar_apikey(request.form["email"].strip(), request.form["password"])
            mp.guardar_config(PEDIDOS_FILE, cfg); msg = "Mipaquete conectado ✅"
        elif accion == "remitente":
            cfg["remitente"] = {x: request.form.get(x, "").strip() for x in
                                ("nombre", "apellido", "celular", "email", "direccion", "nit", "tipo_nit")}
            cfg["origen_dane"] = request.form.get("origen_dane", "11001000").strip() or "11001000"
            cfg["recogida"] = request.form.get("recogida") == "1"
            mp.guardar_config(PEDIDOS_FILE, cfg); msg = "Datos de despacho guardados ✅"
        elif accion == "cotizar":
            ref = request.form["ref"]; p = cargar_pedidos()[ref]
            dane = request.form.get("dane", "").strip()
            if not dane:
                dane, nombre = mp.buscar_dane(cfg.get("apikey"), p["cliente"]["ciudad"])
                if not dane:
                    raise RuntimeError(f"No encontré la ciudad '{p['cliente']['ciudad']}'. Escribe el código DANE (8 dígitos).")
            opciones = mp.cotizar(cfg.get("apikey"), cfg.get("origen_dane", "11001000"), dane, p["items"], p["subtotal"])
            _actualizar_pedido(ref, envio_dane=dane, envio_cotizacion=opciones, envio_cotizado=ahora().isoformat(timespec="minutes"))
            msg = f"Cotizado {ref}: {len(opciones)} opciones"
        elif accion == "guia":
            ref = request.form["ref"]; p = cargar_pedidos()[ref]
            if p.get("mp_code"):
                raise RuntimeError("Ese pedido ya tiene guía.")
            if not cfg.get("remitente", {}).get("direccion"):
                raise RuntimeError("Primero llena los datos de despacho (remitente).")
            opt = next(o for o in p.get("envio_cotizacion", []) if o["empresa_id"] == request.form["empresa_id"])
            code, texto = mp.crear_guia(cfg["apikey"], cfg, p, opt["empresa_id"], p["envio_dane"], request.form.get("cedula", "").strip())
            _actualizar_pedido(ref, mp_code=code, envio_empresa=opt["empresa"], envio_costo=opt["costo"],
                               enviado=ahora().isoformat(timespec="seconds"))
            threading.Thread(target=enviar_guia_pdf, args=(ref,), daemon=True).start()
            msg = f"Guía generada ✅ {opt['empresa']} · código Mipaquete {code}. En unos minutos te llega el PDF al correo y aparece abajo en 'Enviados' con el botón 🖨️ PDF."
        elif accion == "manual":
            _actualizar_pedido(request.form["ref"], enviado=ahora().isoformat(timespec="seconds"))
            msg = "Marcado como enviado"
    except Exception as e:
        err = str(e)

    conectado = bool(cfg.get("apikey"))
    saldo = mp.saldo(cfg["apikey"]) if conectado else None
    pedidos = cargar_pedidos()
    pagados = sorted([p for p in pedidos.values() if p.get("status") == "APPROVED"],
                     key=lambda p: p.get("pagado") or p.get("creado", ""), reverse=True)
    pendientes = [p for p in pagados if not p.get("enviado")]
    enviados = [p for p in pagados if p.get("enviado")][:15]
    r = cfg.get("remitente", {})

    def campo(n, lab, v="", t="text"):
        return f'<div><label>{lab}</label><input name="{n}" type="{t}" value="{esc(str(v))}"></div>'

    h = [f"<!doctype html><html lang='es'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><title>Pedidos UmiClean</title>{PANEL_CSS}</head><body><div class='w'>",
         f"<h1>📦 Pedidos UmiClean</h1><div class='m'>{len(pendientes)} por enviar · {ahora().strftime('%d/%m/%Y %I:%M %p')}</div>"]
    if msg: h.append(f"<div class='c msg'>{esc(msg)}</div>")
    if err: h.append(f"<div class='c err'>⚠️ {esc(err)}</div>")

    if not conectado:
        h.append(f"""<div class='c'><h2>1. Conectar Mipaquete</h2><p class='m'>Usa el mismo correo y contraseña con los que entras a mipaquete.com. No se guarda la contraseña, solo la llave que entrega Mipaquete.</p>
        <form method='post'><input type='hidden' name='k' value='{k}'><input type='hidden' name='accion' value='conectar'>
        <div class='g'>{campo('email','Correo Mipaquete','', 'email')}{campo('password','Contraseña','', 'password')}</div><p><button>Conectar</button></p></form></div>""")
    else:
        h.append(f"<div class='c'><span class='ok'>✅ Mipaquete conectado</span> <span class='m'>· Saldo: {('$' + cop(saldo)) if isinstance(saldo,(int,float)) else 'no disponible'}</span></div>")

    h.append(f"""<details class='c' {'' if r.get('direccion') else 'open'}><summary><b>Datos de despacho (remitente)</b></summary>
    <form method='post'><input type='hidden' name='k' value='{k}'><input type='hidden' name='accion' value='remitente'>
    <div class='g'>{campo('nombre','Nombre',r.get('nombre',''))}{campo('apellido','Apellido',r.get('apellido',''))}{campo('celular','Celular',r.get('celular',''))}
    {campo('email','Correo',r.get('email',''))}{campo('direccion','Dirección de recogida',r.get('direccion',''))}{campo('nit','Cédula o NIT',r.get('nit',''))}
    <div><label>Tipo</label><select name='tipo_nit'>{''.join(f"<option {'selected' if r.get('tipo_nit','CC')==t else ''}>{t}</option>" for t in ('CC','NIT'))}</select></div>
    {campo('origen_dane','Código DANE de origen',cfg.get('origen_dane','11001000'))}
    <div><label>Recogida</label><select name='recogida'><option value='1' {'selected' if cfg.get('recogida',True) else ''}>Que pasen a recoger</option><option value='0' {'' if cfg.get('recogida',True) else 'selected'}>Lo llevo yo</option></select></div></div>
    <p><button>Guardar</button></p></form></details>""")

    h.append("<h2 style='margin-top:26px'>Por enviar</h2>")
    if not pendientes:
        h.append("<div class='c m'>No hay pedidos pendientes. 🎉</div>")
    for p in pendientes:
        c = p["cliente"]
        prods = "<br>".join(f"{it['qty']} × {esc(it['name'])}" for it in p["items"])
        pag = (p.get("pagado") or p.get("creado", ""))[:16].replace("T", " ")
        h.append(f"""<div class='c'><div class='row' style='justify-content:space-between'><b>{esc(c['nombre'])}</b><span class='m'>#{p['ref']} · pagado {pag}</span></div>
        <p style='margin:8px 0'>📍 <b>{esc(c['direccion'])}, {esc(c['ciudad'])}</b><br>📱 <a href='https://wa.me/57{esc(c['celular'])}'>{esc(c['celular'])}</a> · ✉️ {esc(c['email'])}</p>
        <p class='m' style='margin:6px 0'>{prods}</p><p style='margin:6px 0'>Total pagado <b>${cop(p['total'])}</b> · Envío cobrado al cliente: {'GRATIS' if p['envio']==0 else '$'+cop(p['envio'])} · Peso aprox. {mp.peso_pedido(p['items'])} kg</p>
        <form method='post' class='row'><input type='hidden' name='k' value='{k}'><input type='hidden' name='accion' value='cotizar'><input type='hidden' name='ref' value='{p['ref']}'>
        <div style='width:170px'><label>DANE destino (opcional)</label><input name='dane' value='{esc(p.get('envio_dane',''))}' placeholder='auto'></div><button>💲 Cotizar envío</button></form>""")
        if p.get("envio_cotizacion"):
            filas = "".join(f"""<tr><td><b>{esc(str(o['empresa']))}</b>{' <span class=m>(solo oficina)</span>' if o.get('solo_oficina') else ''}</td><td>${cop(o['costo'])}</td><td>~{o['horas']} h</td>
            <td><form method='post' onsubmit="return confirm('¿Generar guía con {esc(str(o['empresa']))} por ${cop(o['costo'])}? Se descuenta de tu saldo Mipaquete.')">
            <input type='hidden' name='k' value='{k}'><input type='hidden' name='accion' value='guia'><input type='hidden' name='ref' value='{p['ref']}'><input type='hidden' name='empresa_id' value='{esc(str(o['empresa_id']))}'>
            <input name='cedula' placeholder='Cédula cliente (opcional)' style='width:150px;display:inline-block'> <button class='v'>Pagar y generar guía</button></form></td></tr>""" for o in p["envio_cotizacion"][:6])
            h.append(f"<table><tr><th>Transportadora</th><th>Costo</th><th>Tiempo</th><th></th></tr>{filas}</table>")
        h.append(f"""<form method='post' style='margin-top:10px'><input type='hidden' name='k' value='{k}'><input type='hidden' name='accion' value='manual'><input type='hidden' name='ref' value='{p['ref']}'>
        <button style='background:#94a3b8'>Ya lo envié por otro lado</button></form></div>""")

    if enviados:
        def _pdfs(p):
            ls = p.get("guia_pdfs") or []
            return " ".join(f"<a href='{esc(u)}' target='_blank'>🖨️ PDF {i}</a>" for i, u in enumerate(ls, 1)) or "—"
        filas = "".join(f"<tr><td>{esc(p['cliente']['nombre'])}</td><td>{esc(p['cliente']['ciudad'])}</td><td>{esc(str(p.get('envio_empresa','—')))}</td><td>{esc(str(p.get('guia_numero') or p.get('mp_code','—')))}</td><td>{_pdfs(p)}</td><td>{p['enviado'][:10]}</td></tr>" for p in enviados)
        h.append(f"<h2 style='margin-top:26px'>Enviados recientes</h2><div class='c' style='overflow-x:auto'><table><tr><th>Cliente</th><th>Ciudad</th><th>Transportadora</th><th>Guía</th><th>PDF</th><th>Fecha</th></tr>{filas}</table></div>")
    h.append("<p style='text-align:center;margin-top:26px'><a href='/admin/salir' style='color:#64748b'>Cerrar sesión</a></p>")
    h.append("</div></body></html>")
    return "".join(h)


@app.route("/admin/prueba-correo")
def prueba_correo():
    """Manda a CORREO_ADMIN los dos correos de una compra de ejemplo (el del cliente y el de UmiClean)."""
    _check_panel()
    ejemplo = {"ref": "PRUEBA-123", "envio": 0, "total": 45000,
               "items": [{"name": "Oxígeno Activo 1KG", "qty": 1, "price": 25000, "total": 25000},
                         {"name": "Suavizante UmiClean 4L", "qty": 1, "price": 20000, "total": 20000}],
               "cliente": {"nombre": "Cliente de Prueba", "celular": "3000000000", "email": CORREO_ADMIN,
                           "direccion": "Calle 93 # 11-26, Apto 301", "ciudad": "Bogotá"}}
    enviar_correos(ejemplo)
    return (f"<p style='font-family:sans-serif;font-size:1.2rem'>✅ Listo: se enviaron los 2 correos de prueba a "
            f"<b>{esc(CORREO_ADMIN)}</b>. Revisa tu bandeja (y Spam) en 1 minuto.</p>")


@app.route("/admin/reporte")
def reporte_manual():
    """Para probar: /admin/reporte?k=<firma de 'reporte'> manda el reporte ahora mismo."""
    if not hmac.compare_digest(request.args.get("k", ""), firma_admin("reporte")):
        abort(403)
    enviar_reporte_diario()
    return "Reporte enviado a " + CORREO_ADMIN


def _ya_se_envio(fecha):
    try:
        with open(REPORTE_FILE) as f:
            return f.read().strip() == fecha
    except Exception:
        return False


def _programador():
    """Revisa cada minuto; a las 9 p. m. (o apenas arranque si ya pasó la hora) manda el reporte una vez al día."""
    while True:
        try:
            t = ahora()
            fecha = t.strftime("%Y-%m-%d")
            if t.hour >= HORA_REPORTE and not _ya_se_envio(fecha):
                with open(REPORTE_FILE, "w") as f:
                    f.write(fecha)
                enviar_reporte_diario()
        except Exception as e:
            print(f"Error en reporte diario: {e}")
        time.sleep(60)


if os.environ.get("REPORTE_DIARIO", "1") == "1":
    threading.Thread(target=_programador, daemon=True).start()


if __name__ == "__main__":
    app.run(debug=True, host="127.0.0.1", port=5000)
