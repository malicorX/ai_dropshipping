# Probe: eBay's own category suggestion without API (2026-12-11)

Method: Seller Hub sell flow (`/sl/prelist/suggest`), product title typed, category read from the
`caty=` URL parameter. Nothing continued past the condition dialog. Browser session, not tool code.

| ASIN | product | eBay suggested | verdict |
|---|---|---|---|
| B0D87HWM4W | shopping basket | 169302 Einkaufstaschen | fits |
| B0CXF78M3P | dumbbell set | 137865 Kurzhanteln | fits |
| B004BA5U78 | brush for carafes | 262376 Krüge & Karaffen | wrong: picks the cleaned object |
| B0FS1CPLDP | brushes for glasses and decanters | 103428 Dekanter | wrong: same pattern |
| B087BNHFLH | long bottle cleaner | none | no suggestion |

Result: 2 of 5. The suggestion cannot be taken unchecked, above all for accessories. The search page's
category list is no better (it lists a tree, and was empty for 3 of 5 full titles).
Note: B087BNHFLH has 103428 (Dekanter) stored from the old API path, which does not fit either.
