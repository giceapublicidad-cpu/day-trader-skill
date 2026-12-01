# Instrucciones para Claude

## Idioma (lo más importante)

- **Responde SIEMPRE en español** al usuario, en cada mensaje, sin excepciones.
- Aunque el código, los registros, los errores o los documentos estén en inglés, la respuesta al
  usuario va en español. Traduce o resume lo que haga falta.
- Antes de enviar cada respuesta, comprueba que está en español.
- Lo que va dentro del repositorio (código, comentarios, mensajes de commit, descripciones de pull
  requests y SKILL.md) puede seguir en inglés, como el resto del proyecto. Los paneles y las alertas
  que lee el usuario van en español.

## El proyecto

- Paneles publicados con GitHub Pages (rama `panel`): cripto (`index.html`) y compras de directivos
  (`acciones.html`), actualizados cada 4 horas por `.github/workflows/panel.yml`.
- Alertas por Telegram (y correo, si se configura) con `trader-timemachine/notify.py`; los
  destinatarios y credenciales son secretos del repositorio.
- Investigación mensual en la rama `research` (`.github/workflows/research.yml`).
- Los estudios y sus resultados están documentados en `trader-timemachine/SKILL.md`.
- La identificación para la SEC va solo en la variable `SEC_USER_AGENT`; nunca en el repositorio.
