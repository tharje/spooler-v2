"""One owner for the printer-visibility rule.

A caller either sees every printer or a fixed set of printer ids. A print or
entry without a printer id (``None`` or ``""``, from older history) always
stays visible: it cannot be attributed to a hidden printer. The same rule
drives Python list filtering and the SQL clause the store builds.
"""

from dataclasses import dataclass

ALL_PRINTERS = "*"


def clean_printers(value):
    """Normalise a printer set to ALL_PRINTERS or a list of id strings."""
    if value == ALL_PRINTERS or value is None:
        return ALL_PRINTERS
    if isinstance(value, (list, tuple)):
        return [str(p) for p in value]
    raise ValueError('printers must be "*" or a list of printer ids.')


@dataclass(frozen=True)
class PrinterScope:
    """Which printers a caller may see: unrestricted, or a fixed id set."""

    ids: frozenset[str] | None = None

    @classmethod
    def from_value(cls, value) -> "PrinterScope":
        if value is None or value == ALL_PRINTERS:
            return cls()
        return cls(frozenset(clean_printers(value)))

    @classmethod
    def from_stored(cls, value) -> "PrinterScope":
        """A stored printer set: missing/"*" is unrestricted; malformed stored
        data fails closed (sees no printer)."""
        if value is None or value == ALL_PRINTERS:
            return cls()
        if isinstance(value, (list, tuple)):
            return cls(frozenset(str(p) for p in value))
        return cls(frozenset())

    @property
    def unrestricted(self) -> bool:
        return self.ids is None

    def id_set(self) -> set[str]:
        return set(self.ids or ())

    def allows(self, printer_id) -> bool:
        """Whether a print/entry with this (possibly absent) printer id is visible."""
        return self.ids is None or not printer_id or str(printer_id) in self.ids

    def allows_printer(self, printer_id) -> bool:
        """Whether a named printer is inside the scope."""
        return self.ids is None or (bool(printer_id) and str(printer_id) in self.ids)

    def sql_clause(self, column: str = "printer_id") -> tuple[str, list]:
        """The store filter for this scope, or ("", []) when unrestricted."""
        if self.ids is None:
            return "", []
        ids = sorted(self.ids)
        if ids:
            return (f"({column} IS NULL OR {column} = '' OR {column} IN ("
                    + ", ".join("?" for _ in ids) + "))"), ids
        return f"({column} IS NULL OR {column} = '')", []


UNRESTRICTED = PrinterScope()
