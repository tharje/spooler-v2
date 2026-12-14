"""The plugin contract: the manifest, the signal registry and the loader.

Round one of the plugin contract (issue #144): a plugin is a directory with a
``plugin.toml`` and a Python entry module; the loader validates the manifest,
orders the plugins by what they require and calls ``setup(core)``. The core
keeps owning state, delivery and lifecycle; a plugin reads state and reacts
to occurrences (see the draft on the issue).
"""
