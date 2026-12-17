# Homewing

**A private voice agent for your browser.** You ask, it opens pages, clicks, types, reads and answers in a browser window of its own. The model, the speech recognition and everything it remembers stay on your computer, and there is nothing to pay. If you prefer, connect your own Claude, GPT, Gemini or other AI account instead.

Homewing is built on the open-source [Freefall](https://github.com/walidboulanouar/freefall) engine. See [credits](#credits).

> **Early version.** It handles short, everyday web tasks. Read [what works and what doesn't](#what-works-and-what-doesnt) first.

## What's different

- **Local by default.** It uses a small model through [Ollama](https://ollama.com). A model from a company is used only if you connect it yourself.
- **Nothing is on until you say so.** Browser control, task memory and saving training data are three separate permissions, and all start off.
- **It asks before steps that are hard to undo**, such as sending, buying and deleting. If you never asked for such a step, the first attempt is refused outright.
- **It checks claims.** An answer with a figure that was on none of the pages it read is sent back, or marked as unchecked.
- **It gets faster.** A task that worked twice the same way is replayed without the model.
- **You can train it.** It can save complete examples of finished tasks for fine-tuning your own model.

## Install

**On a Mac** with an Apple chip (M1 or later) and macOS 14 or later, paste this line into Terminal and press Return:

```bash
curl -fsSL https://raw.githubusercontent.com/jzhanger99/homewing/main/install.sh | sh
```

A window opens that explains what Homewing does and downloads (about 5 GB). Press **Allow and set up**, and wait until it says that Homewing is ready.

Then press **Control + Space** in any app, and talk or type. Escape stops it. While Homewing is open, a chat bar stays at the top of your screen. Type in it or press its microphone; it folds open to show the conversation, and Escape folds it up. You can drag it elsewhere or turn it off. The Dock icon opens a window with settings. If another app or macOS already uses Control + Space, the shortcut is Control + Shift + Space; the window says which, and lets you pick another.

### Press once, then just talk

Press the microphone (or the shortcut) once, and Homewing keeps listening until you press it again, say "stop listening", or lock the Mac. The first time, it asks whether you want that or just one request.

- Say what you need. It does what was meant for it and ignores other talk. If it misses you, start with "Homewing".
- Everything it hears is written down and judged on your Mac. No sound is saved or sent, and what was not meant for it is dropped.
- If you did not say its name, it only looks things up. Each time it wants to press a button or fill something in, it asks for a click. A spoken "yes" never counts.
- While its browser makes a sound, such as a video, and for some seconds after that, it needs its name, and it asks before it changes anything. "Stop" ends what it is doing.
- It is always off when the app starts.

On 60 written phrases that were not used to tune it, it acted on all 30 requests, and on 2 of 30 remarks that were not meant for it.

### Use your own AI account

In Homewing's window, press **Connect another…**, choose Anthropic, OpenAI, Google, OpenRouter, DeepSeek or any service with an OpenAI-style address, and paste your API key. Homewing tries it and then shows the models your account has. One press brings you back to the free model on your Mac.

With a connected model, your requests and the text of the page open in Homewing's browser go to that company, which charges you for use. Sound never does. The key is kept in the macOS keychain, not in a file.

### Good to know

The app brings its own browser (Chrome for Testing), and it cannot read or control your normal one. macOS asks once whether it may use the microphone. It needs no other macOS permission.

You can also download `Homewing-mac.zip` from the [latest release](https://github.com/jzhanger99/homewing/releases/latest). The app is not registered with Apple yet, so macOS blocks the first start of a copy that came through a web browser: go to System Settings > Privacy & Security and press **Open Anyway**.

To remove it, quit Homewing, delete it from Applications, and delete the folders `~/Library/Application Support/Homewing` and `~/.homewing`.

<details><summary><b>In a terminal, or on Linux</b></summary>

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

If your terminal then says `command not found: homewing`, run `uv tool update-shell` and open a new terminal.

Choose what it may do:

```bash
homewing setup
```

Ollama has to be running: open its app, or run `ollama serve`.

</details>

## Your email and accounts

- **"Pull up my email"** opens it in the browser you use every day, where you are already signed in. Homewing cannot see or control anything there. To switch this off: `homewing set everyday off`.
- **"Read my emails"** or **"what's on my calendar today?"** needs Homewing's own browser. The first time, it opens a normal window in which you sign in. Homewing does not control that window and cannot see what you type. Close it when you are done, and Homewing carries on.
- **If your email is not Gmail,** say "my email is Outlook" (or Yahoo, or iCloud).

These sign-ins stay on your computer, in `~/.homewing`. They are not protected by the Mac's Keychain, so anybody who can read your files can use them. Delete the `browser-profile` folders there to sign out of everything. If you connected an online AI service, the pages that Homewing reads, including emails, go to that service.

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

You get `train.jsonl` and `valid.jsonl` in the common chat format that tools such as mlx-lm, Axolotl and Unsloth read. Each example is one step: the text and controls the model saw, and what it wrote. Screenshots are not included. A few dozen tasks is the least that is worth training on. Once your trained model runs in Ollama, LM Studio or vLLM, select it with `homewing set model`.

The files contain text from pages you visited, so check them before sharing.

### Does training work?

A first test on 16 December 2026 says that a model can learn from these examples. `Qwen3.5-0.8B-4bit` was trained with mlx-lm 0.32.2 on 356 saved steps, and then given 40 steps from requests it had never seen:

| | Before | After 400 rounds |
|---|---|---|
| Wrote a command that Homewing can run | 7 of 40 | **40 of 40** |
| Chose the same kind of step, on the same control, as the saved example | 6 of 40 | **15 of 40** |

It learned how to give commands, but still often picks the wrong step, and an answer counted as the same step even if its words were wrong. So this small model is not good enough to use, and it has not been tried on live websites. The model that Homewing comes with has not been trained further.

**Memory is the hard part.** mlx-lm trains most layers of Qwen3.5 in a way that needs far more memory than a 16 GB Mac has: two ordinary runs failed. The test above trained only the last layer, with a small change to the trainer. For real training, use a computer with much more memory, or a model with ordinary attention layers.

## What works and what doesn't

Measured on 16 December 2026 with `qwen3.5:4b` on a MacBook with an M1 Pro chip and 16 GB of memory, on live public websites:

| 30 new tasks, run once on version 0.1.2 | Result | Typical time |
|---|---|---|
| 15 mixed tasks, some on sites not used before | **13 of 15** | 9 s |
| 15 tasks on lists, missing pages and comparisons, which 0.1.2 set out to improve | **14 of 15** | 9 s |

The first row is the one to expect. The two misses there were a site that asked for proof of being human, and a figure that Homewing never found on a long page. Version 0.1.1 got 25 of 30 on other new tasks. Tasks were looking up facts, reading lists, opening pages, filling in simple fields, comparing two Wikipedia articles and maps. Results vary a little from run to run. Searches of the open web are mostly left out, because search engines asked the test browser to prove it was human.

- **Small models make mistakes.** It sometimes picks the wrong item from a list, misjudges a comparison, or answers from memory instead of the page. Check answers that matter.
- **Robot checks:** Homewing never answers them. It stops and asks you to do it in its window.
- **Voice:** tested with computer-generated voices fed in as sound, from speech to finished answer, but not yet with a real microphone. It starts about 1.3 seconds after you stop talking, and can mishear names in a noisy room. Hands-free, a television or a call can be taken for a request, and it cannot hear you while it speaks.
- **Connected AI services** were tested with pretend servers that speak each service's format, not yet with a paid account.
- **Training:** tried once, as an experiment on a much smaller model. See [Does training work?](#does-training-work)
- **Only the browser.** It does not control other apps, and its window does not share your normal browser's sign-ins.
- It reads text and controls, so drawings and video are hard for it. `homewing set see_screen on` adds screenshots, which is slower and little tested.
- **Linux:** the automatic tests pass there, but nobody has used it there yet. Windows is untested.

## Safety

Homewing never types into password or card fields. It asks before steps that look hard to undo, showing exactly what it is about to press. The rules are ordinary code in [rules.py](src/homewing/rules.py) and [agent.py](src/homewing/agent.py), so a web page cannot talk its way past them. They go by the names of controls, though, and a misleading site could still get a click you would not want. Don't leave it alone on accounts that matter. See [SECURITY.md](SECURITY.md).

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
