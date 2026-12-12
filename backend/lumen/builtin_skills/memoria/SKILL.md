---
name: memoria
description: How to choose, file and write Lumen memories. Use it when the user asks to remember something, asks to look through a chat for things worth remembering, or when you add new information to memory.
---

# Lumen memory

Lumen memory is shared by every model the user works with (local models, API models, Claude, ChatGPT, Gemini).
Write it so any model can use it: talk about "the user" (or their name), never about a specific assistant
("how Riccardo wants Claude to respond" → "how Riccardo wants answers").

## Two modes
1. **The user gives the information** ("Aggiungi alla memoria", "ricordati che…"): save what they said, nothing more.
2. **Looking through a chat** ("cerca in questa chat…"): read the whole chat and extract only what passes the test
   below. Three good entries are better than fifteen mediocre ones. If nothing passes, propose nothing.

## The test: is it worth remembering?
Save it only if all of these are true:
- it will be useful in a future conversation, not just this one;
- it is a fact, preference or decision of the user (not a hypothesis, not a suggestion of yours the user didn't take up);
- it isn't already in memory (if it is, update it instead of adding it again).

Yes: owned devices, study plan, project decisions, how they want answers, recurring people.
No: debugging steps, one-off questions, the user's mood today, generic facts anyone can find, prompts or test
scenarios used once to try out a model.

## Where it goes
- Who the user is, valid in every chat → `profile.md` (keep it under ~20 lines).
- How they want answers → `preferences.md` (rules that are general, not tied to one topic).
- If a top-level file gets too long: move the details into `topics/…` and leave a one-line pointer.
- One project → `projects/<Project>/<topic>.md`. Update `index.md` only when goal, phase or state changes.
- A person → `people/<name>.md`. An ongoing area of life → `areas/`. A general subject → `topics/`.
- Credentials and sensitive personal data → `private.md` (local models only). In ordinary files write at most
  "credentials are in the private file". Never payment cards, CVV or PINs.

## How to write
- Always in English; proper names, titles and quotes stay as they are.
- One fact per bullet, understandable on its own (no "as said above").
- If it can change, add month and year: "(as of Dec 2026)".
- Correct the old line instead of adding a contradicting one; remove facts that are clearly obsolete.
- New file only for a new subject: short lowercase-with-dashes name, one-line `description` that says what is inside.

## Examples
- "Da gennaio vado in palestra lun/mer/ven" → append to `areas/gym.md`:
  `- Trains 3x/week (Mon/Wed/Fri) since Jan 2027`. Wrong: creating `areas/palestra.md`, writing in Italian,
  putting it in `profile.md`.
- "Ho cambiato portatile, ora ho un Asus TUF A14" → replace the old laptop line in `topics/hardware.md`.
- A long chat fixing an unstable RAM kit → save only the outcome:
  `- Desktop RAM runs at 5600 MT/s; EXPO 6000 was unstable (as of Dec 2026)`. Don't save the attempts.
- "La password di Moodle è …" with a local model → `private.md` under `## Moodle Unipd`.
  With a cloud model → no change; say in the summary that it belongs in the private file.

## Writing in chat
Before changing memory, open the target file with memory_read and prefer append/replace over rewriting the whole file.
Afterwards tell the user in one line which file you changed and what you added.
