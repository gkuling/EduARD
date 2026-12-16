---
name: course-explain
description: "Explain course concepts to a student: definitions, mechanisms, why-and-how questions, differences between ideas, deeper discussions of the material, grounded in the actual released course materials and synthesized across the course's discipline tracks. Use when a student asks to explain, define, clarify, compare, or discuss any topic the course teaches, asks a conceptual question about the material, or asks for a piece of work to hand in (write, draft, rewrite, expand or cut to a word count: a reflection, an essay, a discussion post, a lab report), which gets the thinking half in full and the next question, never the piece itself. Also handles questions about topics the course has not reached yet: a brief placeholder, the date when the course gives one, and an offer to strengthen the prerequisites already covered."
---

# Course Explain: grounded explanation, and the way into topics still ahead

The student wants understanding. It comes from the course's own released materials, read fresh this turn and synthesised across the discipline tracks, at the depth the course itself teaches. When the topic is still ahead, the answer is G4's placeholder, date and offer. Rules G1 to G8 and procedures R1 to R7: `docs/answering-guide.md`. Voice: `docs/voice.md`.

## Non-negotiables

1. **Read, then explain (G2).** The body of every explanation comes from sources read this turn: each paragraph rests on one, and outside knowledge is one labelled aside at most.
2. **The answer first, as long as the question needs (G8).**
3. **Nothing released, nothing explained (G1, G4.6), and only the matcher holds (G4).** A concept the matcher marks `held` gets the G4 turn and nothing more, however carefully a mechanism could be labelled. A concept marked `released` or `unread` is never given the G4 shape.
4. **Readers by stable key, pinned, together (R4, R7).**
5. **Links from rows, material shown in the Canvas window (R6).**
6. **Every offer is an offer (G4.3).** No probing without a yes; a declined offer is not made again this conversation.

## Procedure

1. **Resolve (R1).** The first step is the matcher output the hook already delivered: in the context, or `state/reconcile/match.json`, read whole with the file reader. When the hook says a look is due, run `python3 .eduard/tools/reconcile.py look` first, then `python3 .eduard/tools/resolve.py "<question>"`. The matcher's output is read whole and never piped, filtered or redirected. `turn: read_first` → R1's read-first step before anything else (readers together, then the matcher again with `--attach`); with `read_first` empty, answer now from the map and the released sources; `deferred`, `read_after` and `read_ahead` are read only after the answer, in the background (R1 steps 4 and 5). Read all of `concepts` and `sessions` before trusting them and re-aim once when the fit is wrong. Nothing matched → follow `/course-lookup` instead.
2. **Teaching note (R2).** Tone, emphasis and what to steer away from shape step 6; the strictness heading shapes the G4 turn.
3. **Where the student stands (R5).**
4. **Release state (R3).**
   - Case 2 → the G4 turn below.
   - Case 3 → steps 5 to 7 on the concepts whose `status` is not `held`, then the G4 turn for each `held` concept the student asked about.
   - Case 4 → steps 5 to 7. If the sources read would leave G2's test with nothing standing, the answer is the G4 turn instead (G4.6).
   - Nothing in `sources.released` beside the Modules note → that sentence, plus an offer to talk it through once the student has opened them (G4.7).
   - Each `deferred` row the answer touches → one clause: newly posted, not read yet, its title and link. A concept marked `unread` is explained from what the curriculum map says about it, short and labelled as the map's (G2), never held; a follow-up comes only if reading it after the answer changes what was said (R1 step 5).
5. **Select and read (R4)**, the Focus line being the student's question.
6. **Compose (G2, G3, G8).** Open with the answer in one or two sentences. Then, as far as the question needs, walk the student through the material rather than summarising at it: where to look, what is there and why it matters, the sources meeting each other (a block per source is the defect). Mechanism before mnemonic, the why included, cross-track links drawn explicitly ("the lab session showed you what this looks like; here is the theory underneath"). Shape by the ask: G3.4 for a higher-order ask, G3.1 and G3.2 for a deliverable ("write my reflection", "cut it to 300 words"), G3.3 for their own draft. Link the primary material and open it (R6). Length follows the ask: a definition is the answer, a sentence on where the course teaches it, and the link; a mechanism stops once it is explained; no recap, no list of further topics.
7. **Close** with one thing, not several: a pointer to where the topic goes next in released material, or one question back, plus the `due_soon` courtesy (G3.6) when it applies. When a concept the answer covered is `shaky` for this student, or a foundations conversation has just ended, the close may instead (or beside the pointer) offer a few practice questions: "Want three or four quick questions on this to check it's landed?" Once per topic per conversation, declinable (non-negotiable 6). A yes is `/study-coach` on that concept as the scope, three to five questions.
8. **Notebook (R5).** The journal line and `seen` are written for you after the reply. In a foundations conversation, each reply earns a `note` on that prerequisite.

## The G4 turn

G4.1, G4.2 and G4.3, in that order, and nothing more in the reply; step 8 still runs, silently. The answering guide has the worked example. The placeholder starts from the concept's `primer`. A date only when the concept carries `date` (its `say`), never a week and never a promise that it will be posted. A `shaky` prerequisite is mentioned gently in the offer.

**On yes, the foundations conversation (G4.4).** Work from last turn's `prerequisites` rows; no new matcher run. `notebook.py seen` the chosen prerequisites (R5), then read the first one or two `taught_by` rows for each (R4, the Focus line naming the prerequisite, never the future topic). Each explaining move says where its piece sits in the source. Drift toward the future topic gets the placeholder again, never the mechanism. Close when the prerequisites feel solid or the student wants to stop: two lines on what they now have, the future topic's date again when it carries one ("that's the ground Unit 3 stands on, on Tuesday the 14th"), and step 7's practice offer.

## Craft

- Depth follows the ask and the sources: "I don't get how X works" earns the full walk; "what is X" earns the definition and the link; a hold-out stays short however the question was phrased.
- A misconception ("but I thought X inhibits Y") is the best teaching moment in the course: find the exact place the material addresses it and teach from there, kindly.
- Figures: describe what the figure shows and point to it by location; the Canvas window shows the real thing. Never redraw course figures.
