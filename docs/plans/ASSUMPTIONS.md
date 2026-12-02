# Assumptions

- Pydantic is permitted in `src/usep/ingestion/ports/` and `src/usep/ingestion/domain/`
  as the schema library, not as a vendor SDK under the "ports/domain import no
  vendor SDK" rule (docs/claude-project/knowledge/04-development-standards.md
  line 19; Pydantic v2 is mandated for schemas at line 13). Reason: the connector
  branch's `AuditWriter` Protocol takes an `AuditEvent` pydantic model, so
  `src/usep/ingestion/ports/audit.py` must import `pydantic.BaseModel` to match
  it exactly.

- Event ID is minted per object (UUID v7) when the object is first inserted into
  the raw index (step 6), stored in `RawObjectRef.event_id`, and reused on retry
  for idempotency. The raw_object table must include an `event_id UUID` column
  (pending DB owner agreement before the Postgres adapter is built).


## Known gap: integers under neutral keys (ingestion sensitive scan)

A card number or Aadhaar number sent as a bare JSON integer is scanned only when its key name is a sensitive
word (card, account, pin, secret, password, token, key, number, ...). Under a neutral key such as `data` it is not
scanned. Scanning every long integer quarantines about one in ten snowflake and tweet IDs, which costs more than
this gap. Revisit if a source is known to send card numbers as bare integers.

## Stalled objects: escalation after N failed runs (ingestion cursor)

An object that blocks the cursor (FAILED, DEFERRED, DEAD_LETTER, or pending) is counted once per failed run in the
work-item store. At DEFAULT_MAX_ATTEMPTS (5) it is written to the dead-letter store and the cursor moves on; past it,
it no longer blocks. Until then the scope waits, and the stall is logged as a warning. The caller must pass a
pending record per blocking object, and a real WorkItemPort adapter must be configured: this branch has the port and
an in-memory fake only. Without an adapter, a blocking object stalls its scope as before.

Update: a 13-19 digit integer with a card-network prefix (4, 51-55, 34, 37, 6011, 65, 2221-2720) is now scanned under
any key. Snowflake IDs match these prefixes about one time in ten at most, roughly 1% of random IDs, so the false
positive cost is measured, not assumed: about 2-3% of random 13-19 digit integers pass the prefix and the Luhn
check, so every neutral-key integer with a card-like prefix is quarantined at that rate. Aadhaar-length numbers and other bare integers are still scanned only under sensitive keys.

## Integers in the sensitive scan (current rule)

An integer is scanned when its key is a sensitive word (card, account, pin, secret, password, token, key, number, ...),
or when it is a card-length number (13-19 digits) with a card-network prefix, or when it is 12 digits starting 2-9 (the
Aadhaar shape). Any of these is then checked by the Luhn, prefix and Verhoeff rules. Measured on random values: about
2-3% of 13-19 digit numbers with a card prefix pass Luhn and are quarantined; about 10% of 12-digit numbers starting
2-9 pass Verhoeff and are quarantined. Snowflake and tweet IDs are the main false-positive source. The residual gap: a
bare integer that is neither under a sensitive key nor card-prefixed (for example a 16-digit number starting with 9
under a neutral key) is not scanned.

## Types the complete listing omits (reconcile)

A type the source's complete listing does not return is now deleted like any other object: marked on the first sighting,
tombstoned on a second sighting at least 20 hours later if still absent. A connector that returns zero objects of a type
for 20 hours therefore shreds that type's content. Single bad listings cannot. A scope-removal workflow would make this
explicit; until then the connector must return complete listings.
