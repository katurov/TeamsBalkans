"""Public landing page (service_documentation) at / — no secrets, built from PB_PUBLIC_BASE_URL."""
from __future__ import annotations

import html


def landing_html(base: str, version: str) -> str:
    b = html.escape(base.rstrip("/"))
    mcp = f"{b}/mcp"
    return f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>PeopleBalkans MCP</title>
<style>body{{font-family:system-ui,-apple-system,Segoe UI,sans-serif;max-width:760px;margin:32px auto;padding:0 16px;line-height:1.5;color:#1d1d1f}}
code,pre{{background:#f3f3f3;border-radius:6px}}code{{padding:1px 5px}}pre{{padding:10px 12px;overflow-x:auto}}
h2{{margin-top:28px}}.url{{font-size:1.15em}}.muted{{color:#666;font-size:.92em}}</style></head><body>
<h1>PeopleBalkans MCP</h1>
<p>MCP-сервер с графом знаний о технологическом сообществе Балкан (Сербия и соседи): люди, организации, события,
доклады, площадки. Инструменты только читают данные: <code>search</code>, <code>get_profile</code>, <code>find_events</code>,
<code>connections</code>, <code>get_talk</code>, <code>ask</code>, <code>query_sparql</code>. Контакты (email, телефоны) в ответах маскируются.</p>
<p class="url">Адрес MCP (Streamable HTTP): <code>{mcp}</code></p>
<p>Доступ только по приглашению: владелец выдаёт личный токен доступа. Без токена сервер отвечает 401.</p>

<h2>Gemini (gemini.google.com)</h2>
<ol><li>Settings → Connected Apps → Custom apps → Add a custom app.</li>
<li>MCP server URL: <code>{mcp}</code> → Next.</li>
<li>Откроется страница этого сервера: вставьте свой токен, проверьте, что запрос идёт от Google, нажмите «Разрешить».</li></ol>
<p class="muted">Требования Google: 18+, США, личный Google-аккаунт, включённая History, интерфейс на английском.
Если автоматическая регистрация не сработает, попросите у владельца Client ID/Secret и введите их в «Advanced features → Show more».</p>

<h2>Claude (claude.ai, Desktop, мобильное приложение)</h2>
<ol><li>Customize → Connectors → «+ Add» → «Add custom connector».</li>
<li>Name: <code>PeopleBalkans</code>, URL: <code>{mcp}</code> → Continue.</li>
<li>OAuth client: «Register automatically». Затем Connect: на странице сервера вставьте токен и нажмите «Разрешить».</li></ol>
<p class="muted">Free — один custom connector; в Team/Enterprise коннектор сначала добавляет Owner.</p>

<h2>ChatGPT (chatgpt.com)</h2>
<ol><li>Plugins → «+» → Add custom MCP server.</li>
<li>Server URL: <code>{mcp}</code>, Authentication: OAuth → «I understand and want to continue» → Create as a plugin.</li>
<li>На странице сервера вставьте токен и нажмите «Разрешить». В чате вызывайте через <code>@</code>.</li></ol>
<p class="muted">По справке OpenAI: только веб; полностью — Business и Enterprise/Edu (в Business добавляет админ), в Pro — с правами read/fetch (все инструменты здесь только читают).</p>

<h2>Claude Code, Cursor и другие клиенты — по токену (Bearer)</h2>
<pre>claude mcp add --transport http peoplebalkans {mcp} \\
  --header "Authorization: Bearer &lt;ВАШ_ТОКЕН&gt;"</pre>
<pre>{{"mcpServers": {{"peoplebalkans": {{"url": "{mcp}",
  "headers": {{"Authorization": "Bearer ${{env:PB_TOKEN}}"}}}}}}}}</pre>

<h2>Права и отзыв</h2>
<p>При подключении по OAuth можно выдать <code>pb.read</code> (всё, кроме ask) и <code>pb.ask</code> (ответы LLM).
Отключить доступ можно в настройках вашего клиента; владелец может отозвать токен — тогда перестают работать и все
подключения, сделанные с ним. Лимит: 60 запросов в минуту на токен, из них 10 — ask.</p>
<p class="muted">Технически: OAuth 2.1 + PKCE S256, DCR (RFC 7591), метаданные <a href="{b}/.well-known/oauth-authorization-server">/.well-known/oauth-authorization-server</a>,
<a href="{b}/.well-known/oauth-protected-resource/mcp">/.well-known/oauth-protected-resource/mcp</a>, состояние <a href="{b}/health">/health</a>. Версия {html.escape(version)}.</p>
</body></html>"""
