from service import localization


class TranslationError(ValueError):
    @classmethod
    def from_response(cls, response: dict, fallback_key: str):
        choice = response["choices"][0]
        if choice.get("finish_reason") == "length":
            return cls(localization.get("translation_limit_reached"))
        if not (choice["message"].get("content") or "").strip():
            return cls(localization.get("translation_empty_response"))
        return cls(localization.get(fallback_key))
