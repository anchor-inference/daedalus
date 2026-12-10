"""Artifacts: typed, versioned sets of files the agent and the operator write together.

The store is ``daedalus.stores.artifacts``; this package holds what is about artifacts rather than
their rows: the rules of each type (``types``), the signed addresses and the walls they are served
behind (``serving``), and the runtime script every artboard loads (``runtime/support.js``).
"""
