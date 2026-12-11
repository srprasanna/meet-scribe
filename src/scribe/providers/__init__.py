"""Vendor adapters, one module per vendor: scribe/providers/<kind>/<vendor>.py.

Vendor SDKs are imported only inside those modules.
"""

from scribe.core.registry import VendorDeclaration

# Every vendor the app offers, listed by hand (design D13).
BUILTIN_VENDORS: tuple[VendorDeclaration, ...] = ()
