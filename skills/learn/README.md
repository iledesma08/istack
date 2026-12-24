# learn

A skill for coding agents (Claude Code, Codex, OpenCode and others) that teaches you a topic over several sessions. The agent writes interactive lessons you open in the browser, asks you to try before it explains, and schedules reviews from what you got right without help.

It works for an idea, a machine, a repository, a practical skill, an exam, a single document, a human language or a whole field. Each has its own file in [`references/cases`](references/cases).

| A part that turns with its graph | A cache you can address |
| --- | --- |
| ![A 3D motor above a torque curve, both controlled by one angle slider](../../assets/learn/motor.png) | ![A 3D cache whose highlighted cells follow an address slider](../../assets/learn/cache.png) |

The screenshots are in Spanish because the agent teaches in your language. The lesson buttons come in Spanish and English.

## Install

```sh
npx skills add iledesma08/istack --skill learn
```

Or copy the folder `skills/learn` from `iledesma08/istack` into your agent's skills folder (`~/.claude/skills/` for Claude Code).

## Use

```
/learn how a brushless motor works
/learn this repository
/learn            # continue where you left off
```

The skill only runs when you call it. Your topics are plain files in `~/learning/<topic>/`. When you finish a lesson, copy the results it gives you and paste them in the chat.

## Requirements

- Python 3.9 or newer. There are no packages to install. It has been used on Linux and Windows 11.
- Chrome or Chromium, so the agent can check each lesson and look at it before you do. If it is not found, set `CHROME_PATH`.

Optional:

- [TextFold](https://github.com/chenxiachan/textfold), for texts you can read at five levels of detail: `uv tool install textfold==0.10.62`.
- Other skills it can use when installed: `sculta` (3D models), `visualize` (simulations), `diagram-design`, `archify`, `prototype`, `research` and `humanizer`.

## Lessons on your phone

The skill can publish the topics you choose with GitHub Pages. It asks first, because those pages are public. See [`publish.md`](references/publish.md).

## Tests

```sh
cd scripts && python3 test_learn.py
```

## Credits

The idea of a workspace with a mission, sources and a glossary comes from the `teach` skill by [Matt Pocock](https://github.com/mattpocock/skills).

The code is under the [MIT licence](../../LICENSE). It includes [three.js](kit/three/LICENSE) and [KaTeX](kit/katex/LICENSE), both MIT, and the font [Atkinson Hyperlegible Next](kit/fonts/OFL.txt), under the SIL Open Font License.
