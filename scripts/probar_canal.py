"""
Prueba del canal de Telegram para compañeros (TELEGRAM_CHANNEL_ID): manda un mensaje de prueba a tu chat y al
canal y explica lo que respondió Telegram. No abre operaciones ni toca la base de datos.

    python scripts/probar_canal.py

En Dokploy: abre la terminal del contenedor de la app y ejecútalo desde /app. Nunca muestra el token.
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from shared.config import settings  # noqa: E402

HINTS = {
    "chat not found": "el ID no corresponde a ningún chat del bot: revisa TELEGRAM_CHANNEL_ID (un canal empieza "
                      "con -100) y que el bot esté agregado al canal.",
    "not enough rights": "el bot está en el canal pero sin permiso para publicar: en el canal, Administradores → "
                         "tu bot → activa 'Publicar mensajes'.",
    "bot is not a member": "el bot no está en el canal: agrégalo como administrador.",
    "need administrator rights": "el bot tiene que ser ADMINISTRADOR del canal con permiso para publicar.",
    "unauthorized": "TELEGRAM_BOT_TOKEN no es válido.",
    "upgraded to a supergroup": "ese chat cambió de ID: usa el que dice 'migrate_to_chat_id' en la respuesta.",
}


def explain(desc: str) -> str:
    low = desc.lower()
    return next((h for k, h in HINTS.items() if k in low), "")


def send(chat_id: str, text: str) -> bool:
    import requests

    try:
        r = requests.post(f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage",
                          json={"chat_id": chat_id, "text": text}, timeout=15)
        data = r.json()
    except Exception as e:
        print(f"   ✗ No hubo respuesta de Telegram: {type(e).__name__}")
        return False
    if data.get("ok"):
        chat = data["result"]["chat"]
        print(f"   ✓ Enviado a «{chat.get('title') or chat.get('first_name') or chat_id}» "
              f"(tipo {chat.get('type')}, mensaje #{data['result']['message_id']})")
        return True
    desc = data.get("description", "sin detalle")
    print(f"   ✗ Telegram respondió: {desc}")
    hint = explain(desc)
    if hint:
        print(f"     → {hint}")
    return False


def main() -> int:
    if not settings.telegram_bot_token:
        print("✗ Falta TELEGRAM_BOT_TOKEN en el entorno.")
        return 1
    ok = True
    print("1) Tu chat privado (TELEGRAM_CHAT_ID):")
    if settings.telegram_chat_id:
        ok = send(settings.telegram_chat_id, "🧪 Prueba del sistema: este es tu chat privado. Todo bien.") and ok
    else:
        print("   - sin TELEGRAM_CHAT_ID")
    print("2) Canal de compañeros (TELEGRAM_CHANNEL_ID):")
    if not settings.telegram_channel_id:
        print("   ✗ TELEGRAM_CHANNEL_ID está vacío: ponlo en Dokploy (Environment) y haz redeploy.")
        return 1
    ok = send(settings.telegram_channel_id,
              "🧪 Prueba del canal: si ves esto, las señales de práctica llegarán aquí.\n"
              "🎓 Práctica en cuenta demo · no es recomendación de inversión.") and ok
    print("\n" + ("✅ Listo: revisa el canal en Telegram." if ok else "❌ Algo falló: mira el detalle de arriba."))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
