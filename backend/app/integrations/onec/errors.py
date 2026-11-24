from typing import ClassVar


class OneCError(Exception):
    """A safe error whose text is independent of the bridge's raw response."""

    messages: ClassVar[dict[str, str]] = {
        "not_configured": "Подключение к 1С не настроено.",
        "settings": "Проверьте переменные подключения, тайм-аут и лимит обращений к 1С.",
        "bridge": "Исполняемый файл моста 1С не найден или недоступен.",
        "config": "Конфигурация моста отсутствует или имеет неверный формат.",
        "config_location": "Поместите конфигурацию моста вне каталога проекта.",
        "unavailable": "Информационная база или соединитель COM недоступны.",
        "authentication": "1С отклонила вход. Проверьте учётную запись и права внешнего соединения.",
        "timeout": "Истекло время ожидания ответа от 1С.",
        "process": "Мост 1С не запустился или завершился до окончания проверки.",
        "protocol": "Мост вернул некорректный ответ MCP.",
        "tool": "Мост не предоставил нужный инструмент или его схема несовместима.",
        "denied": "Операция не входит в разрешённый набор чтения 1С.",
        "read_not_verified": "Администратор ещё не подтвердил, что профиль 1С читает данные без записи.",
        "read": "1С отклонила запрос чтения.",
        "busy": "Все разрешённые соединения с 1С заняты. Повторите проверку позже.",
    }

    def __init__(self, code: str):
        self.code = code
        super().__init__(self.messages[code])


def bridge_error(text: str, default: str) -> str:
    text = text.casefold()
    if any(
        word in text
        for word in (
            "authentication",
            "unauthorized",
            "access denied",
            "invalid credentials",
            "login failed",
            "парол",
            "аутентификац",
            "авторизац",
            "недостаточно прав",
            "отказано в доступе",
        )
    ):
        return "authentication"
    if any(
        word in text
        for word in (
            "подключение к 1с не удалось",
            "сервер недоступен",
            "не удалось найти сервер",
            "class not registered",
            "класс не зарегистрирован",
            "connection refused",
        )
    ):
        return "unavailable"
    return default
