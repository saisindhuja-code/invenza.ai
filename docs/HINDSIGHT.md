# How we use Hindsight

The billing software knows *what* sold. Hindsight remembers *why* things went wrong in the kitchen, and
Invenza.ai uses those reasons for tomorrow's order.

A small restaurant's POS sees sales. It does not see that the chicken ran out at 8:40pm and 14
biryani orders were turned away, that Royal Chicken was late on four Fridays, or that the dairy
quietly put paneer up from ₹400 to ₹430. That lives in the cook's head and in WhatsApp
messages, and it's gone by next week. We save it to a Hindsight memory bank, one event at a time, and
read it back whenever the app plans, warns or answers.

## 1. What goes into memory

Every memory is a `MemoryEvent` (`backend/invenza/memory.py`): what happened, in the words of whoever
said it, with a few structured details.

| Field | Example |
|---|---|
| `note`: the message as sent | "Chicken khatam 8:40 pe, 14 biryani orders mana kiye" |
| `summary`: one plain English line | "Chicken ran out at 8:40pm; 14 chicken biryani orders turned away." |
| `kind` | `stockout`, `waste`, `late_delivery`, `short_weight`, `quality`, `price_change`, `event_demand`, `rule`, `purchase`, `sales_digest`, `note` |
| `author`, `day`, `time` | "Manju (kitchen)", 2026-05-15, 20:40 |
| `data`: details code can count | `ingredient=chicken`, `runout_time=20:40`, `lost_chicken_biryani=14`, `supplier=B` |

`HindsightMemory.retain()` sends each event as one `retain_batch` item:

- **content**: a sentence Hindsight reads to extract facts (`On Friday 2026-05-15 at 20:40, Manju (kitchen) said: "…" Meaning: …`)
- **timestamp**: when it happened, so Hindsight can reason about time
- **context**: "Kitchen message at Ravi's Biryani House", or "Scanned purchase bill at …" for bills
- **metadata**: every field above, so the exact event can be rebuilt from memory later
- **tags**: `invenza`, `week-NN` and `kind-<kind>`
- **document_id**: the event id, so saving the same event twice updates it instead of duplicating it

The bank is created on start-up (`acreate_bank`) with a **retain mission** (keep what matters for
ordering stock: run-outs, waste, supplier problems, price changes, busy nights, the owner's rules,
and what scanned bills say was bought) and a **reflect mission** (answer a busy owner in short
sentences, point to dates, never invent numbers).

## 2. Who writes memory

Memory is shared by three logins, and every event is signed by the person who caused it.

| Where it comes from | Kind of event | Code |
|---|---|---|
| A kitchen message, typed or spoken, English or Hinglish ("2 kg paneer phenk diya") | whatever it describes | `notes.extract_note` → `service.remember` |
| The stores worker receives a delivery that is short, late or bad | `short_weight`, `late_delivery`, `quality` | `ops.receive` → `service.receive` |
| The stores worker or owner saves a scanned bill | `purchase`, plus `price_change` when a regular supplier charged ≥3% above its usual rate | `bills.memory_events` → `service.save_bill` |
| The POS, every Sunday night | `sales_digest` (plates, top dish, busiest hour, chicken used) | `generator.py` |
| The chat, when someone reports something | whatever it describes | `agent.py`, tool `remember` |

## 3. How memory is read back

| Hindsight call | Where | What it is for |
|---|---|---|
| `list_memories` with tags | `HindsightMemory.list_events` | Pull back **every** event up to a date, exactly, with its metadata. The planner, the stock alerts, the supplier scorecard and the Monday message count these. |
| `recall` | `HindsightMemory.recall` | Find events **by meaning**: "why do we keep running out?" matches "chicken khatam" even though no word is shared. Used by the chat's `search_memory` tool. |
| `reflect` | `HindsightMemory.reflect` | Ask Hindsight to **reason over everything** it remembers: "What are the biggest recurring problems and what should Ravi do?" Used on the Memory screen and by the chat's `ask_memory` tool. |

### The replay slider

The owner's replay slider moves from *Day 1* (empty memory) to *today*. Every call above is filtered
to the weeks the app had lived through at that point: `tags=[week-01 … week-NN]` with
`tags_match="any_strict"`, plus the metadata date. In the past, `recall` and `reflect` are also limited
to world and experience facts, so later mental models can't leak in. So at week 2 the agent really
only "knows" two weeks of kitchen life, and you can watch its order get better as memory fills up.

## 4. What memory changes

These are real changes to the order, not just notes on the side:

| What memory says | What changes | Code |
|---|---|---|
| Chicken ran out on 3 of the last 4 Fridays, with orders turned away | Friday's chicken goes up by the plates that were lost, not just the plates that sold | `planner.plan_order` (stockouts) |
| Royal was late on 4 Fridays; the owner said "Friday ko Royal se chicken mat lena" | The supplier switches to Sri Lakshmi, with both reasons quoted | `planner._choose_supplier` (late deliveries, rules) |
| 2 kg paneer thrown away on Fridays | The order explains why to buy less paneer than usual; the dish ideas suggest Paneer 65 to use it up | `planner.plan_order` (waste), `suggest.dish_ideas` |
| Sai Krishna's paneer came 1.3 kg on a 1.5 kg bill | "Weigh it on arrival" on the next order; the scorecard drops | planner warnings, `suggest.supplier_scorecard` |
| A scanned bill shows paneer at ₹430 against the usual ₹400 | "Price went up" on the next paneer order; the scorecard counts a price rise | `bills.memory_events`, planner warnings, scorecard |
| Thursday is an IPL night, and match nights sold more | Thursday's order goes up, citing the match nights it remembers | `insights.event_uplift` |
| A week of losses | The Monday message: money lost to run-outs, waste and short deliveries, with the reason for each | `brief.weekly_facts` |

Every changed line shows a *because…* with the original messages as evidence, so the owner can see
the memory behind the number.

## 5. What happens to a bill

```mermaid
flowchart LR
    A[Bill photo or text] -->|AI reads: store, lines, tax, total| B[Draft]
    B -->|code: match supplier, add up lines + GST,<br/>compare rates with usual| C[Review screen]
    C -->|person corrects and saves| D[(SQLite: bills, expiry log)]
    C -->|retain: purchase + price_change| E[(Hindsight bank)]
    E -->|list_memories| F[Order planner warnings,<br/>supplier scorecard]
    E -->|recall / reflect| G[Chat: where did we buy paneer,<br/>why is dairy costing more?]
```

The AI never decides a number on its own. With pasted text, any number it returns that is not on the
bill is dropped. With a photo, the person checks the reading, and code checks that the lines add up
to the printed total before anything is saved.

## 6. What keeps it honest

- **Numbers come from code.** All quantities and rupee figures are computed in Python from sales and
  remembered events. When the AI writes the Monday message or a chat answer, a guard checks every
  number against the facts and falls back to a template if one was changed or made up (`llm.invented_numbers`).
- **Roles apply to memory too.** The kitchen login never sees money events; the stores login sees
  supplier events and bills; the owner sees everything (`app.py`, `agent.ROLE_KINDS`).
- **It keeps working offline.** Every event is also written to a local mirror file. If Hindsight is
  unreachable, listing and recall fall back to the mirror and the badge at the top says so. A new server
  copy (on Vercel, say) never wipes a bank that already holds memories.
- **Tests never call Hindsight or Groq.** `tests/` use a fake Hindsight client, the local mirror and a fake AI.
