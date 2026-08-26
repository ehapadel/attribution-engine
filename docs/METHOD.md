# Method notes

## Why not the CRM

A CRM is a record of what was entered, not a record of what happened. In the
engagement this engine was built for, records were duplicated and entered in
near-monthly batches, after the sale. Any analysis layer built on top of that
inherits the defect in full, however well presented.

Use the layer that reads the production database. It answers *who paid* with
high confidence, and that is exactly the half of the equation attribution needs.

## Why not UTM

UTM works when the tag survives all the way to the deal record. Without an
integration between the ad platforms and the internal systems, the chain breaks
long before that point, and what arrives is not safe to build a budget on.

Waiting for the integration was a year. Reverse matching was weeks, with tools
already in the building.

## Why not a spreadsheet

Half a million records on one side of the join stops a lookup formula before it
starts, and a manual solution is not repeatable monthly, which is the only
cadence at which the answer is worth anything.

## Normalisation rules

| Field | Rule | Reason |
|---|---|---|
| phone | keep the last `phone_tail` digits (default 9) | survives country codes, spaces, `(0)` prefixes |
| email | trim + lowercase | exact comparison needs one canonical form |
| domain | split on `@`, drop public mailbox domains | a shared `gmail.com` proves nothing |
| company name | split, lowercase, drop stop-words and very short tokens | legal forms make every name look alike |

## Why the ladder stops at the first hit

Combining layers inflates the apparent evidence. A deal matched by phone is
already certain; adding a weaker name match to it does not increase certainty,
it only makes the output harder to audit. Keeping the layers separate is what
makes the file usable for a financial decision, because a reviewer can strip the
85-confidence rows and see what survives.

## Performance

The first working version compared every target row against every source row.
On a database of roughly half a million records that runs for hours.

The fix was structural, not micro-optimisation:

* phone, email and domain become Python `set`s, built once per source → O(1) tests
* company names become an inverted index `token -> {row ids}`, built once
* a name test iterates the *target's* tokens and counts candidate hits, exiting
  as soon as the threshold is reached

Same logic, same results, a run measured in minutes instead of hours.

## Limits

* Attribution measures **contribution** to a path, not sole causation.
* The name layer is probabilistic by nature. It is scored lower and kept in a
  separate column so it can be excluded from any figure that has to hold up.
* A customer absent from every source is reported as `unattributed` rather than
  assigned to the largest channel. Silence is a finding, not a gap to fill.
