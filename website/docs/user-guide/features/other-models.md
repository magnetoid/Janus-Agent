---
sidebar_position: 99
title: "Ask Other Models"
description: "Let the model you talk to ask any other AI model you have set up, for an answer or an image"
---

# Ask Other Models

Any model you use in Janus can ask any other model you have set up. It knows which ones it has and decides when one would help: a second opinion, a check of its own work, a cheap model for simple text, or an image. It is off by default.

## Turn it on or off

```bash
janus config set model_calls.enabled true
janus config set model_calls.enabled false
```

The change counts from the next chat. A running chat keeps what it started with.

## What the model gets

- `list_models` shows all your providers that have a key or a login, with their models for text and for images.
- `ask_model` sends one question to one model. That model sees only the question, not your chat, files or tools.
- `image_generate` takes an optional `model`, so the model can pick who makes the picture. Without it, your usual image model is used.

You can also ask for it: "Ask Claude what it thinks of this text", or "Make the picture with Grok".

Only the model that was named answers. When it fails, for example because the account is empty, Janus says so and does not quietly use another one.

## Keys that stop working

A key can be set and still be refused or out of credit. While the switch is on, the gateway asks each provider one tiny question a day. You get a message the first time, with everything that works, and again when something changes.

A provider that refuses is switched off: the model is no longer offered it. Your key stays where it is, and the provider comes back by itself once a check gets an answer. A timeout or a busy server does not count as a refusal. Your main model is not affected. A single model that is refused is only left out of the list; it comes back when it answers after someone asks it by name.

```bash
janus models list         # what you have and what is off
janus models check        # ask each provider now
janus models check --all  # ask every model, to find those no longer offered
```

`model_calls.check_hours` (24) sets how often; `0` turns the check off. Image-only backends are not asked, because a picture costs more; they follow the login they share with a text provider. Other keys, such as for web search, are not checked.

## OpenRouter

One [OpenRouter key](https://openrouter.ai/keys) adds many makers at once, for text and for images. Add it with `janus model`, or put `OPENROUTER_API_KEY` in `~/.janus/.env`. To make OpenRouter your usual image backend, choose it in `janus tools` under Image Generation.

## Cost and privacy

- Each call is paid by the account it goes to: your subscription, or your balance with that provider.
- `model_calls.max_per_hour` (30) limits the calls of one Janus process, images included. `0` means no limit. The daily check does not count.
- Text calls are in the cost records of Janus. Images are not.
- The question goes to another company. The model is told to leave out keys and private data, but nothing enforces that.

See also [Consensus](./consensus.md), which picks a model by how hard a task is.
