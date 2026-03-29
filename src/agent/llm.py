"""
llm.py — Singleton del LLM base (sin tools bound)

Centraliza la creación del LLM para que agent.py y tools.py compartan
la misma instancia. El LLM base se usa para:
  - Rewriting de queries (simple + HyDE)
  - Generación de SQL (Text-to-SQL)
  - El assistant node usa llm.bind_tools() sobre esta instancia

Migración 1: agregar nuevos providers aquí.
"""

import logging
import os
from typing import Optional

log = logging.getLogger(__name__)

_llm_instance = None


def get_llm():
    """
    Singleton: retorna el LLM base configurado en .env.
    La primera llamada crea la instancia; las siguientes la reutilizan.
    """
    global _llm_instance
    if _llm_instance is None:
        _llm_instance = _create_llm()
    return _llm_instance


def _create_llm():
    provider = os.getenv("LLM_PROVIDER", "huggingface").lower()
    log.info(f"Creando LLM | provider={provider}")

    if provider == "huggingface":
        from langchain_huggingface import HuggingFaceEndpoint, ChatHuggingFace
        token = os.getenv("HF_TOKEN", "")
        model = os.getenv("LLM_MODEL", "Qwen/Qwen2.5-Coder-32B-Instruct")
        endpoint = HuggingFaceEndpoint(
            repo_id=model,
            huggingfacehub_api_token=token,
            task="text-generation",
            max_new_tokens=2048,
            temperature=0.1,
            do_sample=False,
        )
        llm = ChatHuggingFace(llm=endpoint)
        log.info(f"LLM creado: {model}")
        return llm

    # Migración 1 — descomentar el provider elegido:
    # elif provider == "anthropic":
    #     from langchain_anthropic import ChatAnthropic
    #     return ChatAnthropic(
    #         model=os.getenv("LLM_MODEL", "claude-sonnet-4-6"),
    #         api_key=os.getenv("ANTHROPIC_API_KEY"),
    #         max_tokens=2048,
    #     )
    # elif provider == "openai":
    #     from langchain_openai import ChatOpenAI
    #     return ChatOpenAI(
    #         model=os.getenv("LLM_MODEL", "gpt-4o"),
    #         api_key=os.getenv("OPENAI_API_KEY"),
    #         max_tokens=2048,
    #     )

    raise ValueError(
        f"LLM_PROVIDER='{provider}' no reconocido. "
        "Opciones actuales: huggingface"
    )


def reset_llm() -> None:
    """Resetea el singleton — útil para tests y cambio de provider en runtime."""
    global _llm_instance
    _llm_instance = None
