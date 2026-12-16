# Security

## What Homewing promises

- Nothing runs until you turn on the browser permission.
- It works in its own Chrome profile in `~/.homewing`, without your normal Chrome's sign-ins.
- It sends nothing to a remote model or speech service unless you turn on `allow_remote`. That includes Ollama's cloud models. The websites it opens see ordinary visits, and words it looks up go to the search engine.
- It asks before steps whose names say they send, buy, delete or change something, and refuses the first attempt when you did not ask for it.
- It never types into fields for passwords, codes or cards, or any field it cannot identify, and never types a card number. It never answers "prove you are human" checks.
- It opens only http and https pages, does not download files, and never opens or reads a site you blocked, also not through a redirect.
- It asks before opening an address on your own network that you did not name, such as your router.
- Its files are readable only by your user.

## What it cannot promise

- The rules read the names a page gives its controls. A dishonest page can call a harmful button something harmless.
- A link that changes something as soon as it is opened looks like any other link.
- A web page can try to mislead the model. The rules limit what that can lead to, but do not rule it out.
- Task memory and training data contain what you asked for, and training data also contains text from pages. Both are off by default.

## Reporting a problem

Please use "Report a vulnerability" on this repository's Security tab, not a public issue. Problems in the engine itself may belong to [Freefall](https://github.com/walidboulanouar/freefall).
