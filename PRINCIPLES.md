# Project principles

## Solution design

A small improvement isn't worth the added complexity.
For “Stop reply,” it’s simpler to stop the process than to add error-prone logic to keep it alive.
The existing code already starts a new process on the next follow-up.

Before adding rules, step back and ask what you actually need to know.
For the project bell, the question was “Has everyone stopped working?”
Checking whether all agents in the project are idle is simpler and more reliable than asking each agent to report when it’s done.

Avoid relying on unstable external details whenever another approach works.
For example, rely on Claude Code’s message JSON structure only if you must: a change in Claude Code could break the feature even if nothing changes in hi-hive.

Know what the change should achieve and why.
If you’re unsure, ask the user rather than guess.
Use the goal to choose between solutions.

Use what already exists, on its own or in combination, before introducing something new.
For example, use the existing cancelled task state instead of adding stopped. The distinction tells users little but adds another
state to handle.

## CLI

Every command uses strict argument parsing.
Reject unknown options, duplicate or conflicting flags, missing values, and unexpected positional arguments before taking any action.
Never reinterpret invalid syntax as a message, prompt, label, or other data.
Use the standard `--` separator for intentional positional text that begins with a dash.
Errors state the problem and show command-specific usage.

## UX and UI

Light by default, not a dashboard of indicators for every occasion.
Show what matters now; reveal the rest when needed (progressive disclosure).

Familiar solution + 10% creativity.
Start with what people already know; depart from it when the result is clearer or easier to use.

Don't duplicate buttons or other elements without a strong reason.
Show a warning only when there is something to protect; skip the restart warning when nothing is running.

### Examples

- A familiar icon on its own beats an icon with a redundant label.
  If people have to guess, try a clearer icon before adding a label.
- Two independent on/off statuses, four combinations.
  Prefer one indicator with four clear states to two side by side if people can still tell both statuses at a glance.
- Empty section: consider hiding it instead of showing that it has no data.
