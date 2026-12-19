"""Отправка одного текстового сообщения через Telegram Bot API."""
import requests


class TelegramError(RuntimeError):
    """Не удалось подтвердить отправку сообщения."""


def send_message(token: str, chat_id: str, text: str) -> int:
    """Вернуть message_id при успехе; не повторять запрос при ошибке."""
    if not token.strip() or not chat_id.strip():
        raise TelegramError('Не настроены токен или идентификатор чата')
    if not text.strip() or len(text) > 4096:
        raise TelegramError('Сообщение должно содержать от 1 до 4096 символов')
    try:
        response = requests.post(
            f'https://api.telegram.org/bot{token}/sendMessage',
            json={'chat_id': chat_id, 'text': text},
            timeout=10,
        )
    except requests.RequestException:
        # Исключение requests может содержать URL с секретным токеном.
        raise TelegramError('Ошибка соединения; доставка не подтверждена') from None
    if response.status_code != 200:
        raise TelegramError(f'Telegram HTTP {response.status_code}; доставка не подтверждена')
    try:
        data = response.json()
    except ValueError:
        raise TelegramError('Некорректный ответ Telegram') from None
    if not isinstance(data, dict) or data.get('ok') is not True:
        raise TelegramError('Telegram не подтвердил отправку')
    result = data.get('result')
    if not isinstance(result, dict) or type(result.get('message_id')) is not int:
        raise TelegramError('Telegram не вернул идентификатор сообщения')
    return result['message_id']
