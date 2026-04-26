#!/usr/bin/env python3
"""
Newsletter de Instrumentación — Automatización Diaria
------------------------------------------------------
Busca noticias sobre instrumentación industrial, crea una página en Notion
y genera un draft en Gmail con un resumen semanal.

Uso:
    python newsletter.py

Cron diario a las 07:00:
    0 7 * * * cd /ruta/al/proyecto && /ruta/al/venv/bin/python newsletter.py

Variables de entorno requeridas: ver .env.example
"""

import os
import re
import json
import base64
import logging
from datetime import datetime, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import requests
import anthropic
from dotenv import load_dotenv

load_dotenv()

# ─── LOGGING ─────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler("newsletter.log"),
    ],
)
log = logging.getLogger(__name__)

# ─── CONFIG ──────────────────────────────────────────────────────────────────
ANTHROPIC_API_KEY   = os.environ["ANTHROPIC_API_KEY"]
NOTION_TOKEN        = os.environ["NOTION_TOKEN"]
NOTION_PARENT_ID    = os.environ.get("NOTION_PARENT_PAGE_ID", "")
GMAIL_RECIPIENT     = os.environ.get("GMAIL_RECIPIENT", "pani.marcoantonio@gmail.com")
GMAIL_CLIENT_ID     = os.environ["GMAIL_CLIENT_ID"]
GMAIL_CLIENT_SECRET = os.environ["GMAIL_CLIENT_SECRET"]
GMAIL_REFRESH_TOKEN = os.environ["GMAIL_REFRESH_TOKEN"]

NOTION_API_VERSION  = "2022-06-28"
CLAUDE_MODEL        = "claude-sonnet-4-6"
WEB_SEARCH_USES     = 12


# ─── PROMPT ──────────────────────────────────────────────────────────────────
SEARCH_PROMPT = """\
Eres un experto en instrumentación industrial. Hoy es {today}.

Busca noticias de los últimos 7 días sobre los siguientes temas y devuelve SOLO un bloque JSON válido (sin texto adicional):

TEMAS A BUSCAR:

1. MARCAS DE INSTRUMENTACIÓN (nuevos productos, eventos, comunicados):
   - Brooks Instrument: caudalímetros, MFC, Coriolis, clamp-on
   - Furness Controls: presión diferencial, flujo de aire, leak testing
   - Lives International: validación térmica, calibración GxP, ciencias de la vida
   - Unite Electric: instrumentación industrial
   - Camp Beach: instrumentación industrial

2. INDUSTRIA EN CATALUÑA Y ESPAÑA:
   - Empresas ampliando o construyendo nuevas plantas (farmacéutico, químico, alimentario, petroquímico, biotecnología)
   - Convocatorias y resoluciones de ayudas industriales
   - Contratos o proyectos de calibración, validación y metrología
   - Proyectos de automatización o modernización de planta

3. MERCADO GLOBAL:
   - Tendencias de mercado de instrumentación, caudalímetros, sensores
   - Normativas relevantes (FDA, EMA, ISO, ENAC)

Devuelve SOLO este JSON (sin texto antes ni después):
{{
  "semana": "{week_label}",
  "fecha_generacion": "{today}",
  "marcas": [
    {{
      "marca": "nombre de la marca",
      "titulo": "título de la noticia",
      "fecha": "fecha publicación",
      "resumen": "2-3 frases de resumen",
      "oportunidad": "por qué es relevante para vender instrumentación o calibración",
      "url": "https://..."
    }}
  ],
  "industria_espana": [
    {{
      "empresa": "nombre empresa",
      "ubicacion": "ciudad, provincia",
      "titulo": "título noticia",
      "fecha": "fecha",
      "resumen": "2-3 frases",
      "oportunidad": "oportunidad comercial específica",
      "url": "https://..."
    }}
  ],
  "mercado_global": [
    {{
      "titulo": "título",
      "fecha": "fecha",
      "resumen": "2-3 frases",
      "url": "https://..."
    }}
  ],
  "oportunidades_top": [
    {{
      "empresa": "empresa",
      "sector": "sector",
      "necesidad": "qué necesitan",
      "accion": "acción comercial recomendada"
    }}
  ]
}}"""


# ─── NEWS GATHERING ───────────────────────────────────────────────────────────
def gather_news(today_str: str, week_label: str) -> dict:
    """Calls Claude with web_search to gather and structure the news as JSON."""
    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
    prompt = SEARCH_PROMPT.format(today=today_str, week_label=week_label)

    log.info("Buscando noticias con Claude + web search...")
    response = client.messages.create(
        model=CLAUDE_MODEL,
        max_tokens=4096,
        tools=[{
            "type": "web_search_20250305",
            "name": "web_search",
            "max_uses": WEB_SEARCH_USES,
        }],
        messages=[{"role": "user", "content": prompt}],
    )

    text = "".join(block.text for block in response.content if hasattr(block, "text"))

    # Extract JSON block from response
    json_match = re.search(r'\{[\s\S]*\}', text)
    if json_match:
        try:
            return json.loads(json_match.group())
        except json.JSONDecodeError:
            log.warning("Could not parse JSON from response; using fallback structure")

    return {
        "semana": week_label,
        "fecha_generacion": today_str,
        "marcas": [],
        "industria_espana": [],
        "mercado_global": [],
        "oportunidades_top": [],
        "_raw": text,
    }


# ─── NOTION HELPERS ──────────────────────────────────────────────────────────
def _h(text: str, level: int) -> dict:
    key = f"heading_{level}"
    return {"object": "block", "type": key, key: {"rich_text": [{"type": "text", "text": {"content": text}}]}}


def _p(text: str) -> dict:
    return {"object": "block", "type": "paragraph", "paragraph": {"rich_text": [{"type": "text", "text": {"content": text}}]}}


def _divider() -> dict:
    return {"object": "block", "type": "divider", "divider": {}}


def _callout(text: str, emoji: str = "💡") -> dict:
    return {
        "object": "block",
        "type": "callout",
        "callout": {
            "rich_text": [{"type": "text", "text": {"content": text}}],
            "icon": {"type": "emoji", "emoji": emoji},
        },
    }


def _bullet(text: str) -> dict:
    return {"object": "block", "type": "bulleted_list_item", "bulleted_list_item": {"rich_text": [{"type": "text", "text": {"content": text}}]}}


# ─── NOTION PAGE ─────────────────────────────────────────────────────────────
def create_notion_page(data: dict, week_label: str) -> str:
    """Creates a Notion page with the newsletter content. Returns the page URL."""
    headers = {
        "Authorization": f"Bearer {NOTION_TOKEN}",
        "Content-Type": "application/json",
        "Notion-Version": NOTION_API_VERSION,
    }

    title = f"📰 Newsletter Instrumentación — {week_label}"
    today = data.get("fecha_generacion", datetime.now().strftime("%d de %B de %Y"))

    blocks: list[dict] = [
        _h(f"📋 Resumen Semanal — {week_label}", 1),
        _p(f"Fecha: {today}"),
        _divider(),
        _h("🏭 MARCAS DE INSTRUMENTACIÓN", 2),
    ]

    for item in data.get("marcas", []):
        blocks += [
            _h(f"{item.get('marca', '')} — {item.get('titulo', '')}", 3),
            _p(f"📅 {item.get('fecha', '')}"),
            _p(item.get("resumen", "")),
            _callout(f"🔵 Oportunidad: {item.get('oportunidad', '')}", "💡"),
            _p(f"🔗 Fuente: {item.get('url', '')}"),
        ]
    if not data.get("marcas"):
        blocks.append(_p("No se encontraron noticias específicas esta semana."))

    blocks += [_divider(), _h("🇪🇸 EXPANSIÓN INDUSTRIAL — CATALUÑA Y ESPAÑA", 2)]
    for item in data.get("industria_espana", []):
        blocks += [
            _h(f"✨ {item.get('empresa', '')} — {item.get('titulo', '')}", 3),
            _p(f"📅 {item.get('fecha', '')} | 📍 {item.get('ubicacion', '')}"),
            _p(item.get("resumen", "")),
            _callout(f"🔵 Oportunidad: {item.get('oportunidad', '')}", "💡"),
            _p(f"🔗 Fuente: {item.get('url', '')}"),
        ]
    if not data.get("industria_espana"):
        blocks.append(_p("No se encontraron noticias específicas esta semana."))

    blocks += [_divider(), _h("🌍 MERCADO GLOBAL DE INSTRUMENTACIÓN", 2)]
    for item in data.get("mercado_global", []):
        blocks += [
            _h(item.get("titulo", ""), 3),
            _p(f"📅 {item.get('fecha', '')}"),
            _p(item.get("resumen", "")),
            _p(f"🔗 Fuente: {item.get('url', '')}"),
        ]

    blocks += [_divider(), _h("💼 OPORTUNIDADES DE NEGOCIO DETECTADAS", 2)]
    for opp in data.get("oportunidades_top", []):
        blocks.append(_bullet(
            f"{opp.get('empresa', '')} ({opp.get('sector', '')}) — "
            f"{opp.get('necesidad', '')} → {opp.get('accion', '')}"
        ))

    # Build sources
    all_items = data.get("marcas", []) + data.get("industria_espana", []) + data.get("mercado_global", [])
    sources = [i for i in all_items if i.get("url") and i.get("url") != "#"]
    if sources:
        blocks += [_divider(), _h("📚 FUENTES", 2)]
        for idx, item in enumerate(sources, 1):
            blocks.append(_p(f"{idx}. {item.get('titulo', item.get('empresa', ''))} — {item.get('url', '')}"))

    # Notion API: max 100 children per request
    parent = (
        {"type": "page_id", "page_id": NOTION_PARENT_ID}
        if NOTION_PARENT_ID
        else {"type": "workspace", "workspace": True}
    )

    payload = {
        "parent": parent,
        "icon": {"type": "emoji", "emoji": "📰"},
        "properties": {"title": {"title": [{"text": {"content": title}}]}},
        "children": blocks[:100],
    }

    resp = requests.post("https://api.notion.com/v1/pages", headers=headers, json=payload, timeout=20)
    resp.raise_for_status()
    page_id = resp.json()["id"]
    page_url = f"https://www.notion.so/{page_id.replace('-', '')}"

    # Append remaining blocks if > 100
    for i in range(100, len(blocks), 100):
        requests.patch(
            f"https://api.notion.com/v1/blocks/{page_id}/children",
            headers=headers,
            json={"children": blocks[i : i + 100]},
            timeout=20,
        )

    log.info(f"Notion page created: {page_url}")
    return page_url


# ─── HTML NEWSLETTER ──────────────────────────────────────────────────────────
def build_html(data: dict, notion_url: str) -> str:
    """Builds the HTML email body from structured news data."""
    week_label = data.get("semana", "")
    today = data.get("fecha_generacion", "")

    def news_card(item: dict, is_new: bool = False) -> str:
        css_class = "news-item nueva" if is_new else "news-item"
        prefix = "✨ " if is_new else ""
        title = item.get("titulo", "")
        empresa = item.get("empresa") or item.get("marca") or ""
        location = f" | 📍 {item['ubicacion']}" if item.get("ubicacion") else ""
        opp = item.get("oportunidad", "")
        url = item.get("url", "#")
        fecha = item.get("fecha", "")
        resumen = item.get("resumen", "")
        return f"""
        <div class="{css_class}">
          <h3>{prefix}{empresa}{' — ' if empresa else ''}{title}</h3>
          <p class="date">📅 {fecha}{location}</p>
          <p>{resumen}</p>
          {'<div class="oportunidad">🔵 <strong>Oportunidad:</strong> ' + opp + '</div>' if opp else ''}
          <p class="source"><a href="{url}">🔗 Ver fuente</a></p>
        </div>"""

    marcas_html = "".join(news_card(i) for i in data.get("marcas", []))
    if not marcas_html:
        marcas_html = "<p><em>No se encontraron noticias específicas esta semana.</em></p>"

    industria_html = "".join(news_card(i, is_new=True) for i in data.get("industria_espana", []))
    if not industria_html:
        industria_html = "<p><em>No se encontraron noticias específicas esta semana.</em></p>"

    mercado_html = "".join(news_card(i) for i in data.get("mercado_global", []))
    if not mercado_html:
        mercado_html = "<p><em>No se encontraron noticias específicas esta semana.</em></p>"

    opp_rows = "".join(
        f"<tr><td>{o.get('empresa','')}</td><td>{o.get('sector','')}</td>"
        f"<td>{o.get('necesidad','')}</td><td>{o.get('accion','')}</td></tr>"
        for o in data.get("oportunidades_top", [])
    )

    all_items = data.get("marcas", []) + data.get("industria_espana", []) + data.get("mercado_global", [])
    sources_html = "".join(
        f'<li><a href="{i["url"]}">{i.get("titulo") or i.get("empresa","")}</a></li>'
        for i in all_items
        if i.get("url") and i.get("url") != "#"
    )

    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="UTF-8">
<style>
  body{{font-family:Arial,sans-serif;font-size:14px;color:#222;max-width:700px;margin:0 auto;padding:20px}}
  h1{{color:#1a1a2e;border-bottom:3px solid #0066cc;padding-bottom:8px}}
  h2{{color:#0066cc;margin-top:30px;border-left:4px solid #0066cc;padding-left:10px}}
  h3{{color:#333;margin-top:0}}
  .news-item{{border:1px solid #e0e0e0;border-radius:6px;padding:14px;margin:12px 0;background:#fafafa}}
  .news-item.nueva{{border-color:#ffc107;background:#fffdf0}}
  .oportunidad{{background:#e8f4fd;border-left:4px solid #0066cc;padding:8px 12px;margin:8px 0;border-radius:0 4px 4px 0}}
  .date{{color:#666;font-size:12px;margin:4px 0}}
  .source{{font-size:12px;margin-top:8px}}
  table{{border-collapse:collapse;width:100%;margin:15px 0;font-size:13px}}
  th{{background:#0066cc;color:#fff;padding:8px;text-align:left}}
  td{{border:1px solid #ddd;padding:7px}}
  tr:nth-child(even){{background:#f9f9f9}}
  .notion-btn{{display:inline-block;background:#000;color:#fff !important;padding:10px 20px;border-radius:6px;text-decoration:none;font-weight:bold;margin:15px 0}}
  .footer{{margin-top:30px;padding-top:15px;border-top:1px solid #ddd;font-size:12px;color:#666}}
  a{{color:#0066cc}}
</style>
</head>
<body>
<h1>📰 Newsletter Instrumentación — {week_label}</h1>
<p><strong>Fecha:</strong> {today}</p>
<p><a class="notion-btn" href="{notion_url}">📋 Ver versión completa en Notion</a></p>
<hr>

<h2>🏭 MARCAS DE INSTRUMENTACIÓN</h2>
{marcas_html}

<hr>
<h2>🇪🇸 EXPANSIÓN INDUSTRIAL — CATALUÑA Y ESPAÑA</h2>
{industria_html}

<hr>
<h2>🌍 MERCADO GLOBAL DE INSTRUMENTACIÓN</h2>
{mercado_html}

<hr>
<h2>💼 OPORTUNIDADES DE NEGOCIO DETECTADAS</h2>
<table>
  <tr><th>Empresa / Proyecto</th><th>Sector</th><th>Necesidad</th><th>Acción recomendada</th></tr>
  {opp_rows}
</table>

<hr>
<h2>📚 FUENTES</h2>
<ol style="font-size:12px;color:#444">{sources_html}</ol>

<div class="footer">
  <p>📰 Newsletter de Instrumentación · {week_label}<br>
  Generado automáticamente con IA ·
  <a href="{notion_url}">Ver versión completa en Notion →</a></p>
</div>
</body>
</html>"""


# ─── GMAIL ────────────────────────────────────────────────────────────────────
def _gmail_token() -> str:
    resp = requests.post(
        "https://oauth2.googleapis.com/token",
        data={
            "client_id": GMAIL_CLIENT_ID,
            "client_secret": GMAIL_CLIENT_SECRET,
            "refresh_token": GMAIL_REFRESH_TOKEN,
            "grant_type": "refresh_token",
        },
        timeout=10,
    )
    resp.raise_for_status()
    return resp.json()["access_token"]


def create_gmail_draft(subject: str, html_body: str) -> str:
    """Creates a Gmail draft. Returns the draft ID."""
    token = _gmail_token()

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["To"] = GMAIL_RECIPIENT
    msg["From"] = GMAIL_RECIPIENT
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    resp = requests.post(
        "https://gmail.googleapis.com/gmail/v1/users/me/drafts",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        json={"message": {"raw": raw}},
        timeout=15,
    )
    resp.raise_for_status()
    draft_id = resp.json()["id"]
    log.info(f"Gmail draft created: {draft_id}")
    return draft_id


# ─── MAIN ─────────────────────────────────────────────────────────────────────
def main() -> None:
    today = datetime.now()
    today_str = f"{today.day} de {today.strftime('%B')} de {today.year}"
    week_start = (today - timedelta(days=6)).strftime("%-d %b")
    week_end = today.strftime("%-d %b %Y")
    week_label = f"Semana {week_start}–{week_end}"

    log.info(f"=== Newsletter {week_label} ===")

    # 1. Gather news via Claude + web search
    data = gather_news(today_str, week_label)

    # 2. Create Notion page
    notion_url = create_notion_page(data, week_label)

    # 3. Build HTML and create Gmail draft
    html = build_html(data, notion_url)
    subject = f"📰 Newsletter Instrumentación — {week_label}"
    draft_id = create_gmail_draft(subject, html)

    log.info("✅ Newsletter completado!")
    print(f"\n✅ Newsletter listo!")
    print(f"   📋 Notion : {notion_url}")
    print(f"   📧 Draft  : {draft_id} → {GMAIL_RECIPIENT}")


if __name__ == "__main__":
    main()
