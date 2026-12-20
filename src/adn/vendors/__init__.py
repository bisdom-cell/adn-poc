"""多厂商适配层。"""
from .base import VendorAdapter
from .ericsson import EricssonAdapter
from .huawei import HuaweiAdapter
from .nokia import NokiaAdapter

ADAPTERS: dict[str, VendorAdapter] = {a.name: a for a in (EricssonAdapter(), HuaweiAdapter(), NokiaAdapter())}


def get_adapter(vendor: str) -> VendorAdapter:
    return ADAPTERS[vendor]
