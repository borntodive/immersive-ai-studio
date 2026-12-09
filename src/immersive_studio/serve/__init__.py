"""``ias serve``: versioned JSON-lines bridge for native front-ends (the macOS app).

Lives outside ``core/``: it only drives the public pipeline from the outside (see
``docs/SERVE.md`` and ``schemas/serve-<version>.schema.json``).
"""
from .schema import PROTOCOL_VERSION, build_schema, schema_filename, write_schema
from .server import serve_main

__all__ = ["PROTOCOL_VERSION", "build_schema", "schema_filename", "serve_main", "write_schema"]
