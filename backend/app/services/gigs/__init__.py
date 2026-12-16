"""Gigs: paid work a provider offers and pays for (ported from V1 `app/services/gigs`).

* `core` -- taxonomy, text sanitising, availability, the student feed and the
  per-student state (saved / applied / events), plus the ops edit rules.
* `adapters` -- one class per provider feed (Jobicy, any JSON API, RSS/Atom,
  manual). Every network call is server-side, http(s) only, size-capped and
  refuses private addresses.
* `sync` -- fetch, normalise, upsert, close and dedupe; one provider failing
  never changes its gigs or stops the others. The worker runs it on a schedule
  when `GIG_SYNC_ENABLED` is on; ops can run one provider now.

The provider pays, not Nelavista: nothing here touches managed Work or the ledger.
"""
