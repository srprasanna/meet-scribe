"""Vendor adapters, one module per vendor: scribe/providers/<kind>/<vendor>.py.

To add a vendor:

1. Add `providers/<kind>/<vendor>.py`, where the kind is `transcription`, `llm` or `calendar`.
2. In it, declare a `VendorDeclaration`: an id (lower case, digits and "-"), a name, the kind,
   its capabilities, the credential fields it needs and a `ConnectionTester`.
3. Append the declaration to `BUILTIN_VENDORS` below.
4. Import the vendor's SDK only in that module.

   A vendor whose users sign in (OAuth) declares `sign_in` and `multi_account=True` instead of
   fields and a tester: one app registration, several connected accounts. Its provider class
   names the declaration's id in its class line (`class X(CalendarProvider, vendor="x")`), so
   the app builds it with `provider_for(declaration, ...)` and never imports the module.

Nothing else changes: the app stores, shows and tests the credentials from the declaration. A
declaration that is not valid is logged and left out.
"""

from scribe.core.registry import VendorDeclaration
from scribe.providers.calendar.google import GOOGLE
from scribe.providers.calendar.microsoft import MICROSOFT

# Every vendor the app offers, listed by hand (design D13).
BUILTIN_VENDORS: tuple[VendorDeclaration, ...] = (MICROSOFT, GOOGLE)
