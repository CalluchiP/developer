"""
TechServ — Integración con Google Gemini (LangChain)
====================================================
Provee helpers para invocar Gemini (`gemini-3.8-flash` por defecto) usando
los prompts versionados de `prompts/v1/` y extraer texto + tokens reales.
"""

import os
import json
import re
from typing import Dict, Any, List, Optional, Tuple

from src.prompt_loader import get_system_prompt

_llm_instance = None


def is_llm_enabled(ticket_id: str = "") -> bool:
    """Retorna True si GEMINI_API_KEY está configurada y no es un test unitario legacy."""
    if os.getenv("TECHSERV_DISABLE_LLM", "").lower() in ("1", "true", "yes"):
        return False
    if ticket_id.startswith("TKT-TEST-"):
        return False
    return bool(os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"))


def get_llm():
    """Retorna una instancia singleton de ChatGoogleGenerativeAI."""
    global _llm_instance
    if _llm_instance is not None:
        return _llm_instance

    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not api_key:
        return None

    from langchain_google_genai import ChatGoogleGenerativeAI

    model_name = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")
    _llm_instance = ChatGoogleGenerativeAI(
        model=model_name,
        google_api_key=api_key,
        temperature=0.2,
        max_output_tokens=250,
        thinking_budget=0,
        timeout=6,
        max_retries=1,
    )
    return _llm_instance


def extract_text(content: Any) -> str:
    """Extrae texto plano de respuestas de Gemini (str o lista de bloques)."""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(item.get("text", ""))
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(p for p in parts if p).strip()
    return str(content or "").strip()


def extract_tokens(response: Any) -> int:
    """Extrae el total de tokens reales desde usage_metadata."""
    try:
        um = getattr(response, "usage_metadata", None)
        if isinstance(um, dict):
            return int(um.get("total_tokens") or (um.get("input_tokens", 0) + um.get("output_tokens", 0)) or 0)
        if um is not None:
            return int(
                getattr(um, "total_tokens", 0)
                or (getattr(um, "input_tokens", 0) + getattr(um, "output_tokens", 0))
                or 0
            )
    except Exception:
        pass
    return 0


def _parse_json_block(text: str) -> Optional[Dict[str, Any]]:
    """Extrae el primer bloque JSON válido de una respuesta."""
    if not text:
        return None
    # Limpiar fences ```json ... ```
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.MULTILINE)
    try:
        return json.loads(cleaned)
    except Exception:
        pass
    m = re.search(r"\{[\s\S]*\}", text)
    if m:
        try:
            return json.loads(m.group(0))
        except Exception:
            pass
    return None


def classify_and_extract_with_gemini(
    client_input: str,
    history: List[Dict[str, str]],
    prev_state: Dict[str, Any],
) -> Tuple[Optional[Dict[str, Any]], int]:
    """
    Usa Gemini + prompt `atencion_cliente` para clasificar la solicitud,
    extraer slots y redactar una respuesta natural si falta información.
    """
    llm = get_llm()
    if llm is None:
        return None, 0

    try:
        sys_prompt = get_system_prompt("atencion_cliente", "v1")
    except Exception:
        sys_prompt = "Eres el agente de atención al cliente de TechServ."

    hist_str = json.dumps(history[-6:], ensure_ascii=False)
    prev_cliente = json.dumps(prev_state.get("cliente", {}), ensure_ascii=False)
    prev_equipo = json.dumps(prev_state.get("equipo", {}), ensure_ascii=False)

    prompt = (
        f"{sys_prompt}\n\n"
        "IMPORTANTE: Responde ÚNICAMENTE con un objeto JSON válido (sin markdown ni texto extra) con esta estructura exacta:\n"
        "{\n"
        '  "tipo_solicitud": "reparacion" | "venta" | "soporte" | "ambiguo",\n'
        '  "nombre": "string",\n'
        '  "contacto": "string",\n'
        '  "canal_preferido": "email" | "whatsapp" | "sms",\n'
        '  "marca_modelo": "string",\n'
        '  "sintomas": ["string"],\n'
        '  "mensaje_cliente": "string"\n'
        "}\n\n"
        f"Estado previo cliente: {prev_cliente}\n"
        f"Estado previo equipo: {prev_equipo}\n"
        f"Historial reciente: {hist_str}\n"
        f"Mensaje actual del cliente: {client_input}\n"
    )

    try:
        resp = llm.invoke(prompt)
        tokens = extract_tokens(resp)
        raw_text = extract_text(resp.content)
        parsed = _parse_json_block(raw_text)
        if isinstance(parsed, dict):
            # Normalizar tipo_solicitud
            tipo = str(parsed.get("tipo_solicitud", "")).lower().strip()
            if tipo == "soporte_remoto":
                tipo = "soporte"
            if tipo not in ("reparacion", "venta", "soporte", "ambiguo"):
                tipo = "ambiguo"
            parsed["tipo_solicitud"] = tipo
            return parsed, tokens
    except Exception:
        pass

    return None, 0


def generate_chat_reply_with_gemini(
    agent_name: str,
    instruction: str,
    state: Dict[str, Any],
) -> Tuple[Optional[str], int]:
    """
    Genera una respuesta conversacional natural en español usando Gemini
    y el prompt versionado del agente indicado.
    """
    llm = get_llm()
    if llm is None:
        return None, 0

    try:
        sys_prompt = get_system_prompt(agent_name, "v1")
    except Exception:
        sys_prompt = "Eres un asistente profesional de TechServ."

    context = {
        "ticket_id": state.get("ticket_id", ""),
        "cliente": state.get("cliente", {}),
        "equipo": state.get("equipo", {}),
        "diagnostico": state.get("diagnostico", {}),
        "inventario_status": state.get("inventario_status", {}),
        "estado_ticket": state.get("estado_ticket", ""),
    }

    prompt = (
        f"{sys_prompt}\n\n"
        f"Contexto del ticket:\n{json.dumps(context, ensure_ascii=False)}\n\n"
        f"Tarea actual: {instruction}\n"
        "Responde directamente con el mensaje final para el cliente en español (claro, amable y profesional, sin JSON ni bloques de código)."
    )

    try:
        resp = llm.invoke(prompt)
        tokens = extract_tokens(resp)
        text = extract_text(resp.content)
        if text:
            return text, tokens
    except Exception:
        pass

    return None, 0
