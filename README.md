# Homewing

**A private voice agent for your browser.** You ask, it opens pages, clicks, types, reads and answers in a Chrome window of its own. The model, the speech recognition and everything it remembers stay on your computer, and there is nothing to pay.

Homewing is built on the open-source [Freefall](https://github.com/walidboulanouar/freefall) engine. See [credits](#credits).

> **Early version.** It handles short, everyday web tasks. Read [what works and what doesn't](#what-works-and-what-doesnt) first.

## What's different

- **Local by default.** It uses a small model through [Ollama](https://ollama.com). A cloud model is refused unless you turn that on yourself.
- **Nothing is on until you say so.** Browser control, task memory and saving training data are three separate permissions, and all start off.
- **It asks before steps that are hard to undo**, such as sending, buying and deleting. If you never asked for such a step, the first attempt is refused outright.
- **It checks claims.** An answer with a figure that was on none of the pages it read is sent back, or marked as unchecked.
- **It gets faster.** A task that worked twice the same way is replayed without the model.
- **You can train it.** It can save complete examples of finished tasks for fine-tuning your own model.

## Install

You need a Mac with Apple silicon (Linux should work but is less tested), Google Chrome, and about 4 GB for the model.

```bash
brew install uv ollama
```

```bash
ollama pull qwen3.5:4b
```

```bash
uv tool install --python 3.12 "homewing[voice,local-stt] @ git+https://github.com/jzhanger99/homewing"
```

Choose what it may do:

```bash
homewing setup
```

Ollama has to be running: open its app, or run `ollama serve`.

## Use

```bash
homewing ask "look up Ada Lovelace on Wikipedia and tell me who her father was"
```

```bash
homewing
```

The second one keeps the window open and takes requests as you type them. Press Ctrl+C to stop a task. After a task, type `good` or `bad` to teach it.

For voice, download the speech model once, then talk:

```bash
homewing speech install
```

```bash
homewing talk
```

| Command | What it does |
|---|---|
| `homewing status` | Shows the model, speech and permissions |
| `homewing allow browser`, `homewing deny browser` | Turns a permission on or off |
| `homewing block example.com` | Never opens that site |
| `homewing set model ollama:qwen3.5:9b` | Uses another model |
| `homewing forget` | Deletes remembered tasks and training data |

## Train your own model

1. Turn saving on: `homewing allow save_training_data`
2. Use Homewing, and type `good` after tasks that went well.
3. Write the examples out: `homewing export my-data --only-good`

You get `train.jsonl` and `valid.jsonl` in the common chat format that tools such as mlx-lm, Axolotl and Unsloth read. Each example is one step: everything the model saw, including the controls it could choose from, and what it wrote. Load your trained model into Ollama and select it with `homewing set model`.

The files contain text from pages you visited, so check them before sharing.

## What works and what doesn't

Measured on 16 December 2026 with `qwen3.5:4b` on one Apple silicon Mac, on live public websites:

| Test | Result | Typical time |
|---|---|---|
| 11 tasks used during development | 11 of 11 | 9 s |
| 10 new tasks, run once | 7 of 10 | 6 s |

The first set was also used for tuning, so the second number is the fairer one. Three more development tasks are left out because search engines and PyPI asked the hidden test browser to prove it was human.

- **Robot checks:** Homewing never answers them. It stops and asks you to do it in its window.
- **Voice:** tested with generated audio and a stand-in for the speech model, not yet with a real microphone.
- **Training:** the exported examples are tested for completeness, but nobody has trained a model on them yet.
- **Only the browser.** It does not control other apps, and its window does not share your normal Chrome's sign-ins.
- **Small models make mistakes.** It miscounted a list in our tests. Check answers that matter.
- It mostly reads text and controls, so maps, drawings and video are hard for it. `homewing set see_screen on` adds screenshots, which is slower and little tested.

## Safety

Homewing never types passwords or card numbers. The rules are ordinary code in [rules.py](src/homewing/rules.py) and [agent.py](src/homewing/agent.py), so a web page cannot talk its way past them. They go by the names of controls, though, and a misleading site could still get a click you would not want. Don't leave it alone on accounts that matter. See [SECURITY.md](SECURITY.md).

## Develop

```bash
uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -e ".[dev]"
```

```bash
.venv/bin/python -m pytest tests_homewing
```

| Folder | What it is |
|---|---|
| `src/homewing/` | Homewing: the browser, rules, memory, training data and command line |
| `src/freefall/` | Freefall's engine, unchanged, so that its updates can be merged |
| `app/`, `clients/` | Freefall's own Mac, Windows and Linux apps. Homewing does not use them |
| `docs/FREEFALL.md` | Freefall's README |

Freefall's `tests/` need a folder path without spaces.

## Credits

The engine that streams commands from the model and runs them through a safety check is [Freefall](https://github.com/walidboulanouar/freefall), by Walid Boulanouar and its contributors. Their full history is kept here. Homewing is not affiliated with Freefall or OpenAI.

MIT licensed: see [LICENSE](LICENSE) and [NOTICE](NOTICE).
