"""Provider registry."""

from __future__ import annotations

from ..errors import ErrorCode, VMError
from ..models import ProviderKind
from .base import (
    BaseProvider,
    DiscoveredVM,
    ProviderAvailability,
    ProviderContext,
)
from .virtualbox import VirtualBoxProvider
from .vmware import VMwareProvider

_PROVIDER_CLASSES: dict[ProviderKind, type[BaseProvider]] = {
    ProviderKind.VMWARE: VMwareProvider,
    ProviderKind.VIRTUALBOX: VirtualBoxProvider,
}


def create_provider(context: ProviderContext) -> BaseProvider:
    provider_class = _PROVIDER_CLASSES.get(context.vm.provider)
    if provider_class is None:
        raise VMError(
            ErrorCode.PROVIDER_NOT_INSTALLED,
            f"Provider {context.vm.provider.value} 尚未实现",
            remediation="v1 支持 vmware 和 virtualbox；ESXi/vCenter 为后续版本预留。",
        )
    return provider_class(context)


def provider_availability() -> list[ProviderAvailability]:
    items = [VMwareProvider.availability(), VirtualBoxProvider.availability()]
    items.append(
        ProviderAvailability(
            provider=ProviderKind.ESXI.value,
            installed=False,
            error="ESXi/vCenter Provider 为后续版本预留",
        )
    )
    return items


async def discover_all(
    providers: list[str] | None = None,
    search_paths: list[str] | None = None,
) -> list[DiscoveredVM]:
    selected = {item.lower() for item in providers} if providers else None
    results: list[DiscoveredVM] = []
    errors: list[str] = []

    if selected is None or ProviderKind.VMWARE.value in selected:
        try:
            results.extend(await VMwareProvider.discover(search_paths))
        except VMError as exc:
            errors.append(str(exc))
    if selected is None or ProviderKind.VIRTUALBOX.value in selected:
        try:
            results.extend(await VirtualBoxProvider.discover(search_paths))
        except VMError as exc:
            errors.append(str(exc))
    if selected and any(
        item not in {ProviderKind.VMWARE.value, ProviderKind.VIRTUALBOX.value}
        for item in selected
    ):
        errors.append("ESXi/vCenter 发现尚未实现")

    if not results and errors:
        raise VMError(
            ErrorCode.PROVIDER_NOT_INSTALLED,
            "没有发现任何虚拟机",
            details={"errors": errors},
            remediation="安装对应虚拟化软件，或通过 --search-path 指定虚拟机目录。",
        )
    return results
