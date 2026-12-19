# Your POS knows what you sold. It has no idea what you couldn't sell.

*Draft article. Each team member should rewrite it in their own voice: change the opening, add
what you personally built, and fill in the [brackets]. Check the content guide for length, where to
publish and which tags or links it requires.*

---

At 8:40 on a Friday night, the chicken runs out at a 40-seat biryani restaurant in Bengaluru. For the
next hour, the staff turn away fourteen biryani orders. The billing software records a quiet end to
the evening: fewer sales than last Friday, nothing more. On Monday the owner orders the same 8 kg of
chicken, from the same cheap supplier who was late again, and the whole thing happens again.

This is the problem we built **Invenza.ai** for. Point-of-sale software is
very good at counting what was sold. It is blind to everything else: the orders you couldn't take, the
paneer that went sour, the delivery that arrived 1.3 kg short, the supplier who quietly raised a
price. That knowledge lives in the cook's head and a WhatsApp group, and it is gone by next week.

## Memory as the missing piece

Invenza.ai is an ordering assistant that sits next to the billing software. The kitchen team
sends it short messages, typed or spoken, in English or Hinglish:

> "Chicken khatam 8:40 pe, 14 biryani orders mana kiye"
> "Royal ka chicken 9:50 pe aaya"
> "2 kg paneer phenk diya"

Each message is saved to a [Hindsight](https://hindsight.vectorize.io) memory bank as a structured
event: the words as sent, a one-line meaning, who said it and when, and details code can count
(which ingredient, how many orders were lost, which supplier). Hindsight gives us three ways to use
that memory back:

- **List** every event up to a date, exactly, so the planner can count run-outs and late deliveries.
- **Recall** by meaning, so "why do we keep running out?" finds "chicken khatam" with no shared words.
- **Reflect** over everything remembered, to answer "what keeps going wrong?" with dates as evidence.

## What the memory changes

Each evening Invenza.ai proposes tomorrow's order, line by line, next to two other numbers: *what
you usually order* and *what a sales-only forecast says*. When memory changes a number, it says why
and shows the original messages:

- Friday's chicken goes up, because it ran out on 3 of the last 4 Fridays and orders were turned away.
- The supplier switches to Sri Lakshmi, because Royal was late on 4 Fridays and the owner said so.
- Friday's paneer order is smaller than the usual one, and the app points to the 2 kg that keeps getting thrown away.

The best part of the demo is the **replay slider**. Drag it to Day 1 and memory is empty: the agent can
only repeat the usual order. Step forward week by week and you watch it learn. Under the hood, every
Hindsight call is filtered by week tags, so at week 2 the agent really only knows two weeks of
kitchen life.

## Bills: teaching memory from paper

[Describe this part yourself if you built it.] The newest feature is bill scanning. Stores staff
photograph any purchase bill (a regular supplier or the corner shop) or paste its text. The AI reads
the store, every line and the printed total. Then plain code takes over: it matches the store to a
known supplier, adds up the lines plus GST and checks them against the total, and compares each rate
with what that supplier usually charges. A person checks the reading before saving.

When a bill is saved, Hindsight learns two things: the purchase itself, and any price rise. So when
the dairy bills paneer at ₹430 instead of ₹400, the next paneer order carries a warning, the supplier
scorecard counts a price rise, and the owner can ask the chat "why is dairy costing more?"

## One rule we didn't break

We wanted a restaurant owner to be able to trust every number. So we split the work strictly: **code
does the maths, memory gives the reasons, the AI only words them.** Every quantity and rupee figure is
computed in Python. When the AI (Qwen on Groq) writes the Monday summary or a chat answer, a guard
checks every number in its output against the facts; if one was changed or invented, it falls back to
a template. The bill reader follows the same rule: with pasted text, any number the AI returns that
isn't on the bill is dropped.

## Three people, one memory

The owner, the chef and the stores worker each log in and see only what their job needs. The chef
never sees money; the stores worker never sees sales. But they all write to the same memory. When the
stores worker weighs a short delivery, the owner's next order already warns about it.

## What I learned

[Write 3–5 sentences of your own here: the hardest bug, a design decision you'd defend, what surprised
you about building with memory, what you'd build next.]

## Try it

The code is at [GitHub link]. It runs without any keys (memory goes to a local file and the chat uses
built-in rules), and with `HINDSIGHT_API_KEY` and `GROQ_API_KEY` it uses the real services. The demo
restaurant, Ravi's Biryani House, and its suppliers are made up.

*Built by [team name]: [names].*
