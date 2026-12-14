"""Native GigaChat authentication and function calling; secrets stay in memory."""
import json
import os
import ssl
import time
import uuid
from pathlib import Path

import requests

from .providers import ProviderError, ProviderResponse, ToolCall


def tls_failure(exc):
    """Classify wrapped OpenSSL errors without exposing request data."""
    pending, seen = [exc], set()
    while pending:
        error = pending.pop()
        if not isinstance(error, BaseException) or id(error) in seen:
            continue
        seen.add(id(error))
        if isinstance(error, ssl.SSLCertVerificationError):
            code = getattr(error, "verify_code", None)
            category = {9: "сертификат ещё не действует", 10: "сертификат просрочен",
                        18: "самоподписанный сертификат", 19: "недоверенная цепочка",
                        20: "не найден сертификат издателя", 21: "не удалось проверить цепочку",
                        62: "имя узла не совпадает с сертификатом"}.get(code, "сертификат не прошёл проверку")
            return f"{category} (OpenSSL {code})" if isinstance(code, int) else category, False
        pending.extend([error.__cause__, error.__context__, getattr(error, "reason", None), *error.args])
    reason = str(exc).upper()
    if "CERTIFICATE_VERIFY_FAILED" in reason:
        return "сертификат не прошёл проверку", False
    if "UNEXPECTED_EOF" in reason or "EOF OCCURRED" in reason or "SSL_ERROR_SYSCALL" in reason:
        return "соединение прервано при обмене по TLS", True
    return "не удалось установить защищённое соединение", False


class GigaChatProvider:
    def __init__(self, config):
        self.credentials = (os.getenv('GIGACHAT_AUTH_KEY') or os.getenv('GIGACHAT_CREDENTIALS', '')).strip().removeprefix('Basic ')
        if not self.credentials:
            raise ProviderError('Задайте GIGACHAT_AUTH_KEY или GIGACHAT_CREDENTIALS. Для автономного режима используйте config/agent.json')
        self.model = config.get('model', 'GigaChat-3-Ultra')
        self.url = config.get('base_url', 'https://api.giga.chat/v1/chat/completions')
        self.scope = config.get('scope', 'GIGACHAT_API_PERS')
        self.timeout = config.get("model_timeout_seconds", 45)
        self.token_limit = {"max_tokens": config["model_max_tokens"]} if "model_max_tokens" in config else {}
        self.http = requests.Session()
        bundle = config.get("ca_bundle_file")
        if bundle:
            bundle_path = Path(bundle)
            if not bundle_path.is_absolute():
                bundle_path = Path(__file__).resolve().parents[2] / bundle_path
            if not bundle_path.is_file():
                raise ProviderError("GigaChat: не найден файл доверенных сертификатов из конфигурации")
            self.http.verify = str(bundle_path.resolve())
        self.token = None
        self.expires_at = 0
        self.states = {}

    def _request(self, method, url, **kwargs):
        stage = "авторизация" if url.endswith('/oauth') else "список моделей" if url.endswith('/models') else "ответ модели"
        # Never replay a possibly billed completion after an ambiguous failure.
        completion = url.endswith("/chat/completions")
        attempts = 2
        # Session.verify alone can be superseded by REQUESTS_CA_BUNDLE.
        if isinstance(self.http.verify, str):
            kwargs["verify"] = self.http.verify
        for attempt in range(1, attempts + 1):
            try:
                response = getattr(self.http, method)(url, timeout=self.timeout, **kwargs)
                response.raise_for_status()
                return response
            except requests.exceptions.SSLError as exc:
                reason, transient = tls_failure(exc)
                if transient and not completion and attempt < attempts:
                    time.sleep(1)
                    continue
                raise ProviderError(f"GigaChat ({stage}): {reason}. Проверка TLS включена.") from None
            except requests.RequestException as exc:
                status = getattr(exc.response, 'status_code', None)
                retryable = isinstance(exc, (requests.Timeout, requests.ConnectionError)) or status in (429, 500, 502, 503, 504)
                delay = 1
                if completion:
                    retryable = status == 429
                    if retryable:
                        retry_after = exc.response.headers.get("Retry-After", "2")
                        if retry_after.isdecimal() and len(retry_after) <= 3 and int(retry_after) <= 10:
                            delay = max(1, int(retry_after))
                        else:
                            retryable = False
                detail = f"HTTP {status}" if status else "ошибка сети или таймаут"
                if retryable and attempt < attempts:
                    print(f"  ↻ GigaChat ({stage}): {detail}; попытка {attempt + 1}/{attempts}", flush=True)
                    time.sleep(delay)
                    continue
                raise ProviderError(f'GigaChat ({stage}): {detail}; попыток: {attempt}') from None

    def _post(self, url, **kwargs):
        response = self._request('post', url, **kwargs)
        try:
            return response.json()
        except ValueError:
            raise ProviderError('GigaChat: некорректный JSON') from None

    def _access_token(self):
        if not self.token or time.time() >= self.expires_at - 60:
            payload = self._post(
                'https://ngw.devices.sberbank.ru:9443/api/v2/oauth',
                headers={'Authorization': 'Basic ' + self.credentials, 'RqUID': str(uuid.uuid4()),
                         'Accept': 'application/json'},
                data={'scope': self.scope},
            )
            try:
                self.token = payload['access_token']
                self.expires_at = float(payload['expires_at']) / 1000
            except (KeyError, TypeError, ValueError):
                raise ProviderError('GigaChat: в ответе авторизации нет токена или срока действия') from None
        return self.token

    def _resolve_model(self):
        if self.model != 'auto':
            return
        try:
            response = self._request('get',
                self.url.rsplit('/chat/completions', 1)[0] + '/models',
                headers={'Authorization': 'Bearer ' + self._access_token()},
            )
            response.raise_for_status()
            models = [item['id'] for item in response.json()['data']
                      if item.get('id', '').startswith('GigaChat')]
            if not models:
                raise ProviderError('GigaChat: нет доступных моделей для чата')
            preferred = ('GigaChat-3-Ultra', 'GigaChat-3-Pro', 'GigaChat-3-Lightning', 'GigaChat-2', 'GigaChat-2-Pro', 'GigaChat-2-Max', 'GigaChat')
            self.model = next((name for name in preferred if name in models), sorted(models)[0])
            print('Модель GigaChat: ' + self.model)
        except requests.RequestException as exc:
            status = getattr(exc.response, 'status_code', None)
            raise ProviderError(f'GigaChat: список моделей HTTP {status}' if status else 'GigaChat: список моделей недоступен (TLS/сеть/таймаут)') from None
        except (KeyError, TypeError, ValueError):
            raise ProviderError('GigaChat: некорректный список моделей') from None

    def respond(self, messages, tools, session, *, force=None):
        if force is not None and force not in [t["function"]["name"] for t in tools]:
            raise ValueError("Функция вне списка разрешённых")
        self._resolve_model()
        native = []
        for message in messages:
            if message['role'] == 'tool':
                native.append({'role': 'function', 'name': message['name'], 'content': message['content']})
            elif message.get('tool_calls'):
                call = message['tool_calls'][0]
                entry = {'role': 'assistant', 'content': message.get('content') or '',
                         'function_call': {'name': call['function']['name'],
                                           'arguments': json.loads(call['function']['arguments'])}}
                if self.states.get(call['id']):
                    entry['functions_state_id'] = self.states[call['id']]
                native.append(entry)
            else:
                native.append({'role': message['role'], 'content': message.get('content') or ''})
        body = {"model": self.model, "messages": native, "stream": False, **self.token_limit}
        if tools:
            body.update(functions=[tool["function"] for tool in tools], function_call={"name": force} if force else "auto")
        payload = self._post(
            self.url, headers={"Authorization": "Bearer " + self._access_token()}, json=body,
        )
        try:
            message = payload['choices'][0]['message']
            call = message.get('function_call')
            calls = None
            if call:
                call_id = str(uuid.uuid4())
                arguments = call['arguments']
                if not isinstance(arguments, dict):
                    raise ValueError('Invalid arguments')
                calls = [ToolCall(call['name'], arguments, call_id)]
                self.states[call_id] = message.get('functions_state_id')
            return ProviderResponse(content=message.get('content'), tool_calls=calls, usage=payload.get("usage"))
        except (KeyError, IndexError, TypeError, ValueError):
            raise ProviderError('GigaChat: неверный формат ответа модели') from None
