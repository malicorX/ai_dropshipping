# Claim check before export (2026-12-11)

`dropship_desk/claim_check.py` runs in every CSV export (new, draft, revision). A statement
stays only if the local model quotes a passage that really is in the Amazon facts, its
numbers are there, and no advertising word is added. An unsupported title, or a model that
cannot be reached, stops the item. Dropped statements are listed in `report.json`
(`claims_dropped`).

Measured with 26 statements from three products, labelled by the builder before the first
run: 12 of 12 true kept, 14 of 14 invented dropped. The model is small and the set is small.

Known miss: a sentence that mixes a supported and an invented part can pass whole
(glass brushes: "... sicheren Halt und ... leichte Handhabung auch bei kleinen Räumen").
The check also cannot see that Amazon contradicts itself (bag B0D87HWM4W: 40 x 27 x 28 cm
in the bullets, 27 x 27 x 28 cm in the table).
