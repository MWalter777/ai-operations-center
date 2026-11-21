"""Name -> provider lookup table."""

from .base import ModelProvider, ProviderAlreadyRegisteredError, ProviderNotFoundError


class ProviderRegistry:
    def __init__(self) -> None:
        self._providers: dict[str, ModelProvider] = {}

    def register(self, provider: ModelProvider, *, replace: bool = False) -> None:
        name = getattr(provider, "name", None)
        if not name:
            raise ValueError(f"{type(provider).__name__} must define a non-empty 'name'.")
        if name in self._providers and not replace:
            raise ProviderAlreadyRegisteredError(
                f"Provider '{name}' is already registered.", provider=name
            )
        self._providers[name] = provider

    def unregister(self, name: str) -> None:
        if self._providers.pop(name, None) is None:
            raise ProviderNotFoundError(f"Provider '{name}' is not registered.", provider=name)

    def get(self, name: str) -> ModelProvider:
        try:
            return self._providers[name]
        except KeyError:
            available = ", ".join(sorted(self._providers)) or "none"
            raise ProviderNotFoundError(
                f"Unknown provider '{name}'. Available providers: {available}.",
                provider=name,
            ) from None

    def names(self) -> list[str]:
        return sorted(self._providers)

    def __contains__(self, name: object) -> bool:
        return name in self._providers
