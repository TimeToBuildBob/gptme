"""Serialize and update named provider tables without copying configuration layers."""

from typing import TYPE_CHECKING, cast

import tomlkit
from tomlkit import TOMLDocument
from tomlkit.items import AoT

if TYPE_CHECKING:
    from tomlkit.container import Container

    from .models import ProviderConfig


def _add_provider_to_doc(
    doc: "TOMLDocument | Container",
    provider: "ProviderConfig",
    *,
    merge: bool = False,
    with_base_url: bool = True,
) -> None:
    """Insert or replace the ``[[providers]]`` entry named ``provider.name``."""
    provider_table = tomlkit.table()
    provider_table.add("name", provider.name)
    if with_base_url:
        provider_table.add("base_url", provider.base_url)
    keys = ("api_key", "api_key_env", "default_model", "tool_format")
    for key in (*keys, "model_tool_formats"):
        if value := getattr(provider, key):
            provider_table.add(key, value)

    if "providers" not in doc:
        doc.add("providers", tomlkit.aot())
    elif not isinstance(doc["providers"], AoT):
        # Defaults use providers = []; valid inline arrays need conversion too.
        # Appending a regular table to a TOML Array would write invalid TOML.
        normalized = tomlkit.aot()
        for entry in doc["providers"]:
            table = tomlkit.table()
            table.update(entry)
            normalized.append(table)
        doc["providers"] = normalized

    providers = cast("AoT", doc["providers"])
    for idx, existing_provider in enumerate(providers):
        if existing_provider.get("name") == provider.name:
            if merge:
                from .user import _merge_config_data

                merged = _merge_config_data(
                    dict(existing_provider), dict(provider_table), _root=False
                )
                provider_table = tomlkit.table()
                provider_table.update(merged)
            providers[idx] = provider_table
            break
    else:
        providers.append(provider_table)
