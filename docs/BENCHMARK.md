# Lena remembers the story itself

Lena is a local storyteller and companion with long-term memory. There are no lorebooks or story cards to maintain. She keeps every passage, links it by the names and words it contains, and between sessions she "dreams" the story into short portraits of its people, places and ideas.

We tested her against two well-built alternatives on 95 questions about two long stories, using the same two local models for every system. With the larger model she scored **87.5** out of 95, against **75** for a standard retrieval setup and **45.5** for story cards. With the small model she scored **79.5**, which is more than the retrieval setup managed with the large one.

Lena Retrieval (RAG) Story cards

| System | Model | Facts (67) | Current state (15) | Inference (13) | Total (95) |
| --- | --- | --- | --- | --- | --- |
| Lena | 26B | 62 | 14 | 11.5 | 87.5 |
| RAG | 26B | 53 | 13.5 | 8.5 | 75 |
| Story cards | 26B | 32 | 9 | 4.5 | 45.5 |
| Lena | E4B | 57.5 | 12 | 10 | 79.5 |
| RAG | E4B | 49 | 11.5 | 6 | 66.5 |
| Story cards | E4B | 27.5 | 9 | 2 | 38.5 |

## The test

The corpus is two roleplay stories written with an AI narrator. It is not edited prose. Turns alternate between narrator and player, out-of-character notes are mixed in, characters go by several names, and there are typos and retcons. That is the kind of text Lena is meant for.

**512,000** words in total

**453,000** *The Hound*, about the length of *The Lord of the Rings*

**59,000** *Rebuilding Legacy*

**95** questions, plus long-form writing tasks

- **Facts (67):** specific details from anywhere in the story, often early on. "What fake identities did the forger give them?"
- **Current state (15):** things that changed, where only the latest version is right. "Where does the crew live at the end?"
- **Inference (13):** questions that need the whole arc. "How did Marlowe's relationship with Annie change over time?"

Facts and current-state answers were scored against answer patterns, and every miss was checked by hand for correct answers worded differently. Inference answers were graded by hand. Partial answers got half credit.

## Three systems, set up fairly

### Lena

- Every story turn is a memory, tagged with its names and word stems.
- Recall walks those tags and adds vector search, with no model calls. It returns a block of up to 10,000 characters.
- Background dreaming adds summaries of stretches of time and a portrait of each recurring subject.
- Answers use Lena's own system prompt.

### Retrieval (RAG)

- The same story passages, embedded with the same model Lena uses (nomic-embed-text v1.5).
- The question is embedded, and the closest passages fill the same 10,000 characters.
- A standard "answer from this context" prompt.

### Story cards

- 125 cards (characters, places, factions, events) written by the 26B from passages across both stories, the work of a diligent user keeping a lorebook current.
- A card is included when one of its keywords appears in the question or the recent story, up to 6,000 characters.
- The most recent 16,000 characters of the story are always included, so this system saw the most text.

All three ran on the same models with the same answer settings: up to 400 tokens, temperature 0.2, thinking off. The RAG and story-card runs were made a few days before Lena's final run, on the same corpus and the same questions, and they don't depend on anything Lena builds.

## Usable from the first minute

Dreaming is not a setup step. Lena answers from the raw story right after import, and every dream makes her better. The chart shows the 82 automatically graded questions (facts and current state) at each point of the first dream over both stories, averaged over three runs. The times are the model's inference time on one GPU up to that stage, from an earlier and slower version of the dream process.

Lena, 26B Lena, E4B RAG, same 82 questions

**Right after import**, Lena already matches the retrieval setup. **Within the first hour**, when the time summaries are done, she passes it on both models. The character portraits add the rest.

This chart uses automatic grading only, so its numbers are lower than the hand-checked totals above. The two last points differ only by compression of long portraits. That step leaves the 26B unchanged and costs the E4B about two points, which is within run-to-run variation.

- **Dreaming runs on its own.** It starts after a set idle time (30 minutes by default), once enough new memories have arrived. The idle time is adjustable, and automatic dreaming can be turned off.
- **It never blocks you.** Send a message and Lena finishes the one step in progress, then answers. The next idle stretch picks up where the last one stopped.
- **A big import dreams in an afternoon or overnight.** With the current dream process, *The Hound* alone (453,000 words) imported in about 5 minutes, embeddings included, and dreamed in about 4 hours of wall-clock time, producing 302 temporal summaries and 132 gists.
- **In everyday use you barely notice it.** A dream is about 7 to 20 model calls and finishes within 5 minutes.

### Without the embedding model

Lena uses vector search, but it is not what carries her. We ran the same 95 questions with the embedding model switched off, so she could only follow the names and words that link her memories, plus her dream portraits. Scores out of 95, graded the same way as the main table.

| System | 26B | E4B |
| --- | --- | --- |
| Lena, fully dreamed | 87.5 | 79.5 |
| Lena, fully dreamed, no embeddings | 85 | 78 |
| Lena, just imported, no embeddings | 73.5 | 55.5 |
| RAG | 75 | 66.5 |
| Story cards | 45.5 | 38.5 |

Fully dreamed, she loses almost nothing without embeddings and still beats the RAG setup on both models. Fresh from import with no embeddings, she is close to RAG with the 26B and well ahead of story cards on both. Recall without embeddings takes a median of 0.14 seconds.

## Writing the next scene

The same request went to each system, with each system's own context: Lena's recall and the recent story, or the cards and the recent story. Short excerpts from the middle of each scene are below.

"Continue the story, picking up the scene a week later back at the compound, with Volkova discussing a pending move for the clan to some land that will be given to them along the Lena River."

Story cards · 26B

> "The transition cannot be permanent," Volkova says, her voice cutting through the low murmur of the room. "The Zarya Complex is a fortress, but it is also a cage. Aegis will eventually realize that the resources being diverted here aren't just lost—they're being repurposed."
> 
> "It offers natural defenses, isolation, and most importantly, a way to move the clan away from the eyes of the Aegis satellites. We can establish a permanent settlement there. A true sovereign territory."

A capable scene built from the cards: Volkova, the complex and the Guardian title are right. It stays at the level of the cards, with no thread from the recent story.

Lena · 26B

> Greta sat at the long wooden table, her posture upright, though the fatigue that had been a mere whisper a week ago had settled into a persistent, heavy ache in her bones. She moved with a careful deliberation, her movements slightly slower, her usual predatory grace tempered by a strange, inward-focused caution. She hadn't told anyone—not even you, though the bond between you had become a sanctuary of unspoken tenderness and shared, protective warmth.
> 
> Greta reached out, her hand resting momentarily on her stomach beneath the table, a gesture so subtle it would have been lost on anyone but you. Through the bond, she sent you a flicker of something intense and primal: a fierce, territorial hunger. The idea of a permanent home, a true den, was no longer just a strategic necessity; it was a biological imperative.

**Drawn from memory:** Greta's pregnancy is still a secret at this point in the story, and the shared bond and the "den" are hers and Marlowe's. None of this was in the request. It came from her portrait and the recalled scenes.

Lena · E4B (the small model)

> "The Lena River," she repeated, her eyes fixed on the blue line. "It flows from the mountains. It has deep currents. If we are moving that far, we need more than just resources. We need time to settle. And we need to know the local fauna. The predators."
> 
> She looked at you, a subtle, almost imperceptible shift in her expression—a blend of concern and a deep, underlying maternal protectiveness.

**Drawn from memory:** Greta thinks like the fox she is and carries the same protectiveness. **One slip:** this version seats Markov at the meeting, though by this point in the story he is held in the brig.

## What it ran on

**Tesla P100** 16 GB, for Gemma 4 26B-A4B (Q4_0)

**GTX 1070** 8 GB, for Gemma 4 E4B (Q4_K_M)

**0.26 s** median recall time per question

**0** model calls during recall

All the model work happens in the dream, in the background. In the earlier run charted above, the first dream over both stories took about 15 hours of inference on the P100: under an hour for the time summaries, then the portraits of 215 subjects, largest first. The current process is much faster. Times from the earlier run are inference time. Both models are community "uncensored" variants of Google's Gemma 4, which the stories' content needs. Every system used the same two models.

## Limits of this test

- One corpus: two stories by one author, both written as roleplay.
- One grader. The scoring rules are written down and were applied the same way to all three systems, but grading by hand is the softest part of any test like this.
- The main table is a single run per system. The dreaming curve averages three runs per stage, which shows the run-to-run spread is about two points out of 82.
- Lena still misses some early specifics, such as a price or a password mentioned once, when the question shares few words with the passage.

Lena is open source under the AGPL-3.0. The stories are the author's own and are quoted here only in short excerpts.
