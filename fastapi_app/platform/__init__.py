"""Platform domain: tenancy, module registry, and authorization.

Dependency direction:
- platform.modules does not import routers, engines, or tenancy models.
- platform.tenancy does not import calculation engines.
- platform.access may import tenancy models and the module registry.
- Routers may import platform.access. Engines must not import platform.
- financial and corporate packages are not split in this phase; existing
  modules stay where they are and call platform.access at the router edge.
"""
