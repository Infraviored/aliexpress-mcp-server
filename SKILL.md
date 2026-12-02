---
name: aliexpress
description: Shop on AliExpress — search, compare offers as checkout prices them, turn a shopping list into a ready cart and hand out the checkout link. Use for AliExpress items, URLs, item IDs, prices from China. Never pays.
---

Never check out or pay: the user gets the checkout link and clicks pay.

Before the first search, ask once (unless they said): global sellers OK
(cheaper, 2–4 weeks) or Choice only (about a week)? Pass `choice_only=True` or
per item `seller: "choice"`. Mixed answer: run shop_list both ways and say what
the speed costs.

## Shopping list → cart

1. `shop_list(items, list_name=…)` plans it. Say its "For the user" part; give
   the user the page address it names (served by the MCP, never published) and open it.
2. Fix what the notes flag. Repeated or suspicious variant names: look at
   `get_variant_images`, then set `match` to the kind of article ("N16R8 board",
   not "N16R8" — the cheap hits were bare modules) or pin `sku_id` + `qty`.
   Often-faked parts (ICS-43434, branded chips): `get_product_reviews(only_low=True)`.
3. `shop_list(items, list_name=…, apply=True)`. Report every "Plan vs cart" difference.
4. Give the checkout link and the checkout totals it printed.

Cart questions: `view_cart(summary=…, options=…)` — pass your recommendation;
publish its page the same way. Existing lines onto a list: `set_cart_list`.
The cart page is one page for all lists (one header, one total, rows grouped by Choice and
global, a note when the rows do not add up to the checkout). Its numbered "Zu entscheiden"
items change price or date and have no buttons: add one `decide add` card per item
(`--option` per choice, `--recommend`), as `view_cart` tells you. Items that change nothing
are notes; do not turn those into questions. (Product comparisons stay on the pick page below.)
Real total for any lines: `checkout_preview`. What one article (or Choice vs Kombi vs global offer) really costs, with import charges and cart interaction: `real_cost` (prices the cart with and without it; never estimate). One product, N pieces: `best_offer`.

## Reports

**The answer to every product search is ONE `decide_report` page, nothing else.** There is no other
generator for research pages (the old `make_report` is gone): searching, comparing, a better price, a parts list.
Never hand-written HTML. In chat give two or three sentences and the recommendation; the page does the rest. Do not
ask the question in chat, do not put it on a `decide` card, do not write a table in chat. Give the page address (served
locally by the MCP, never published).

How the page is built:
- **One category per need**, never per offer: "Mikrocontroller", "IC-Sockel", "IR-LED". Every offer for that need is a
  card in it (the alternatives); he picks one per category. Two ways to buy the same part are two cards in ONE category.
- **`need` on the category** (pieces he needs) and **`pack` on every card** (pieces per listing unit: 1 for a single chip,
  10 for a 10-pack). `price` is per listing unit. The page then shows on every row, computed, the line total, the price
  per piece and "N Stück für Bedarf M" (orange when short); `qty` defaults to enough packs for the need.
- **Nothing on top:** no summary boxes, no totals in front of the parts (the bar at the bottom shows the live total).
  Risks belong in the card's `verdict`; `notes` (shown collapsed) only for what concerns the whole page, rarely.
- `default: "yes"` on your recommendation, one per category. Current findings only: rebuild the page when a fact
  changes (a cheaper chip that suffices goes in as the "yes", not as a footnote).

**One page type for everything the user decides: the decision page.** For a big or finished cart call
`decide_cart` (the real cart, one compact row per line; Ja = checked, Nein = unchecked, Löschen = removed, quantity,
multi-select with "N markiert: Ja / Nein / Löschen"). Do not describe a long order in prose and do not ask
him in chat which lines to keep: send the page, then pass his message to `apply_selection`.
Give the page as its server address (http://<host>:8765/<token>/<name>.html, plain text, no backticks): opened through
the dashboard's port route it keeps his choices and shows "In den Korb", which runs `apply_selection` on the report
server itself after a second tap and shows the result on the page; nothing comes to the chat then. What it did is
appended to `applied.log` in the report folder: read it before you talk about the cart. "Chat" still sends the choice
(with notes) to you as before.

**The best deal is checked BEFORE the page is built, never after, and every candidate is verified by LOOKING at it.**
`decide_cart` compares EVERY line (global seller, Choice or Kombi-Knaller) with other sellers, Choice offers and Kombi-Knaller
offers (same pieces, shipping, import charge and discounts; a Kombi price only counts with 3+ combo pieces in total). Only a
strictly cheaper offer is ever a candidate; a dearer one never shows. It is slow (a background job: if the answer says
"Still running", call `decide_cart(job_id=...)`). Search hits are often different articles (a 0,44 € ring against a 20 € hotend),
so a candidate is NOT put on the page by itself: the answer lists each one with a comparison picture (original left, offer right).
Read every picture, decide it is the same product in the same variant and pack, then call `decide_cart` again with
`approved_alternatives=[cart_ids]`. The approved ones appear pre-selected as a row with a "Günstiger" (or "Kombi-Knaller") pill under
the line, which itself is set to Nein; Ja on the new row adds the offer (into the combo cart for Kombi) and removes the old line
(`replaces`). A price under 40 % of the goods is rejected without a look; a line without match words stays pending with a note.
Tell the user which you approved and which not, and why. `decide_cart` also merges cart lines of the same need (same list and item, query or
need name) into the cheapest single line when that is cheaper than the split: the answer lists each merge ("MERGED LINES"), tell
the user.

**Fill your opinion on every row.** He decides on your judgement: `opinions` in `decide_cart`, `verdict` / `rating` /
`fit` on each card of `decide_report`. One sentence per row: why this one, what to watch, the rating where it matters,
for car parts whether the seller names his model. Short titles (a few words): the row shows one line, two for the opinion.

**Cards of `decide_report`:** each offer needs `item_id`, `sku_id` and `qty`; the server reads pack, price, shipping,
Choice/Kombi and import charge from the product page itself (typed `price`/`pack`/`ship` are only a fallback, the row
then says "Preis nicht geprüft"). Rows bought TOGETHER (2× a 3-pack + 1× a 1-pack of one item) share a `"way"` key, so
shipping and import charge count once. Every section shows a coverage line (channels searched, priced, skipped and
why): read it before you tell him something was checked. Add `fit` where the part must fit something (a car model: say whether the seller names it,
"✓ Highland genannt" or "Modell nicht genannt"). The page has Ja / Vielleicht / Nein, a quantity and a live ESTIMATE of
the total; its button hands the choice to the chat as text plus a json block (through the ClaudeVoice dashboard). Pass
that message unchanged to `apply_selection`: it puts every "Ja" in the cart. Then `view_cart`, and tell him the real
prices against the estimate. Show him the page by writing its file path as plain text in chat (the dashboard turns it
into a card), and give the local address too. Search more than the first page and more than one wording when the
product allows it. The cart and the plan pages (`view_cart`, `shop_list`) have their own builders. Never publish these
pages (Artifact tool or any web service): they hold the user's cart.

## Orders

`list_orders(status="", since="", details="open")` reads "My orders" (read only). It writes
`orders.json` and `orders.csv` into the report folder (path in the answer) and a report page with pictures
(send that page; the chat shows no pictures). Status is normalised (wartet_auf_zahlung, in_bearbeitung,
versandt, zugestellt, abgeschlossen, storniert, rueckerstattung) next to AliExpress' own text. `details`
adds delivery date and tracking for open orders. Cancelled orders are hidden unless `status="storniert"` or `include_cancelled=True`. It never pays, confirms or changes anything.

## Rules

- Choice cheaper than a global seller (goods + shipping + import charge)? Take
  Choice, don't ask.
- Buy to need. A bigger pack only when it is cheaper per piece.
- One cart line per part: every line pays an import charge, and at a global
  seller its own shipping.
- Never compare offers by the search price (cheapest variant, often bait).
- Hand out the list's checkout link, never "the ticked lines": the link holds exactly the list.
  Checking lines is verified against the cart afterwards: say every line the answer names as "NOT checked".
- Ask before `remove_from_cart` on lines the MCP did not add.
- Offer only what the user asked for. Every word of the request that decides the
  product ("High Speed", "matt", "black", brand, size) must be in the offer's
  FULL title or variant; read the title, do not shorten it into something else.
  Never show an option that is dearer and no better than another one in the same
  list (same promise, higher price): leave it out. Show 2–4 alternatives that differ in
  something the user can care about (price per piece, delivery, brand, pack), and say what.
- Pack sizes: Pack size is resolved automatically from listing LOT / numberPerLot,
  unitContentSkuMap, variant names ("5PCS", "10 Stück", "5 Paar"), and listing title.
  Pass `packs="5 black=5; 1 black=1"` to override ambiguous variant names. Check the product
  page when `best_offer` warns that no pack size was found.
- Need several pieces (8 sensors, 5 buttons)? `search_products(..., pieces=N, match="…")` prices the top hits
  for exactly N pieces (pack ladders, shipping, import, discounts) and ranks by net total. The plain
  search price is the cheapest single variant: a dearer-looking item with a "10PCS" variant is often cheaper.
- Any saving counts, even 0.50 €. `search_products(cart_id=…)` ends with a verdict against that cart line;
  `recheck_cart(list_name=…)` goes through the lines of a list and names every swap that saves money.
- Kombi-Knaller (Bundle Deals): The Kombi channel is always swept when searching for needs (across
  default and orders sorts) and deduped against normal search hits. Pass `combo_only=True` to filter results
  exclusively to Kombi hits. Search hits marked "Kombi" ship in a separate cart (`add_to_cart(combo=True)`,
  `view_cart` reads it). 3 or more such pieces in the combo order pay NO import charge, which is why they are
  often much cheaper: prefer them. `shop_list` does this itself: it prices Kombi hits without the charge when the
  plan reaches 3 combo pieces (and puts the charge back when it does not), reports a "Kombi-Knaller order" apart
  from the main cart, and `apply=True` puts those lines into the combo cart. The combo cart is ordered on its own
  checkout page; "Limit exceeded, remove N items" means order it in several rounds, each with 3+ pieces
  (ALIEXPRESS_COMBO_MAX_LINES sets the limit the plan splits by, 0 = unknown). Adding a variant already in the combo
  cart REPLACES its line (new cart_id): pass the total quantity. Check the combo cart price against the plan.
- Kombi lines are handled like main cart lines: `select_cart_items`, `remove_from_cart` and `update_cart_quantity`
  take their cart_id too (an id the main cart lacks is tried in the Kombi-Knaller cart). `kombi_check(list_name=…)`
  (background job like `recheck_cart`) names the lines of a list that are cheaper as Kombi-Knaller, without import
  charge, and spreads them over orders. Searches go through the same pacing gap as every call and are cached for
  30 min; during a bot check they stop with a message instead of deepening it.
- Call budget: at most 12 AliExpress calls per minute over everything (25 per minute ended in a bot
  check, seen in the call log). A quick `search_products` with `pieces` prices at most 4 NEW product pages
  per request and names the rest as "not priced": ask again, the first ones are cached and cost nothing.
  Long jobs (`recheck_cart`, `kombi_check`) run slower instead of skipping. Do not run two of them at once.
- Fewer calls, fewer bot checks. The server pauses 2–3.5 s between calls, remembers product
  pages for 3 h on disk and, after a bot check, pauses every call for 10 min (calls fail
  fast with "bot check active"). Search first, then look closely at 2–4 candidates only,
  not every hit; never run many `best_offer` calls in a row for the same question.
- Image bot check ("select all images with …", the pause message names `captcha.py`): solve it
  yourself, do not ask the user. `.venv/bin/python captcha.py start` in the background, Read the
  numbered picture, `captcha.py answer <tile numbers>`, Read the next picture, repeat until
  `passed` (`v` when new tiles keep coming and none match). Then tell the user it passed.
- Complaints and support: `dispute_status` reads a return/refund case (status, the reason given, evidence, what the page still allows, the history). A closed case offers no appeal on the page; the way on is the support chat. `support_chat` (open, human, send, read, close) talks to customer service: the first contact is a bot (Eva) that must hear "Human Support" until a person answers (`human` does it). Write in the user's words and facts only (order, dates, tracking, evidence already uploaded); state legal grounds only where they are certain, never invent paragraphs. Never order, pay or cancel through it. Close the chat when done: it holds the browser profile.
- Login: never ask the user to log in. Every cart tool first asks AliExpress whether the saved session is
  alive (the order list answers "expired" for a guest, the cart does not) and, if not, runs `login.py`:
  the profile has the account and its saved password, the script opens it on a virtual screen, types the
  password and clicks "Anmelden". Only when that fails does the message say so; then
  `import_profile.py --ask` is the last resort. Never write into the cart as a guest.
- "Bot check not passed" (slider): do not keep calling (every call extends it). Fastest way out:
  `.venv/bin/python import_profile.py --ask` — the user passes the check once in a real Chrome
  (remote-browser card in the dashboard, run it in the background and tell him), the cookies
  are imported. Otherwise wait 15–30 min.
