from .base import ProviderRegistry, BaseProvider, TranslationProvider, ParseProvider, ProviderMeta

from . import mineru, deepl

__all__ = [
    'ProviderRegistry', 'BaseProvider', 'TranslationProvider', 'ParseProvider',
    'ProviderMeta', 'mineru', 'deepl', 'registry',
]

registry = ProviderRegistry
