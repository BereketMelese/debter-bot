import json
from pathlib import Path
from typing import Callable

from app.config import PROJECT_ROOT

SUPPORTED_LANGS = ("am", "en")
DEFAULT_LANG = "am"


class I18nCatalog:
    def __init__(self, locales_dir: Path | None = None) -> None:
        self._dir = locales_dir or (PROJECT_ROOT / "locales")
        self._catalogs: dict[str, dict[str, str]] = {}
        self._load()

    def _load(self) -> None:
        for lang in SUPPORTED_LANGS:
            path = self._dir / f"{lang}.json"
            with path.open("r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError(f"Locale file {path} must contain a JSON object.")
            self._catalogs[lang] = {str(k): str(v) for k, v in data.items()}

        # Ensure strict key parity across Amharic and English
        am_keys = set(self._catalogs["am"].keys())
        en_keys = set(self._catalogs["en"].keys())
        if am_keys != en_keys:
            missing_in_en = sorted(am_keys - en_keys)
            missing_in_am = sorted(en_keys - am_keys)
            raise ValueError(
                f"Translation key mismatch! Missing in en.json: {missing_in_en}; "
                f"Missing in am.json: {missing_in_am}"
            )

    def get(self, lang: str, key: str, **kwargs: object) -> str:
        resolved_lang = lang if lang in self._catalogs else DEFAULT_LANG
        template = self._catalogs[resolved_lang].get(key)
        if template is None:
            raise KeyError(f"Missing translation key '{key}' for language '{resolved_lang}'")
        return template.format(**kwargs) if kwargs else template

    def translator(self, lang: str) -> Callable[..., str]:
        resolved_lang = lang if lang in self._catalogs else DEFAULT_LANG

        def _t(key: str, **kwargs: object) -> str:
            return self.get(resolved_lang, key, **kwargs)

        return _t

    def all_variants(self, key: str) -> frozenset[str]:
        """Return all language variants of a key (e.g. for matching ReplyKeyboard buttons)."""
        return frozenset(self._catalogs[lang][key] for lang in SUPPORTED_LANGS)

    def export_all(self) -> dict[str, dict[str, str]]:
        """Export translation dictionaries for the companion Mini App."""
        return {lang: dict(entries) for lang, entries in self._catalogs.items()}


catalog = I18nCatalog()
