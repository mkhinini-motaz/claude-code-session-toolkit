# app-walk

A skill for checking a finished app on its real screens, in a browser or on a phone emulator, with one or two agents. It covers which steps to choose, what to prepare first, a brief to copy, how to check a claim before calling it a defect, and how to close the round.

    ./install.sh app-walk    # copies SKILL.md to ~/.claude/skills/app-walk

The rules come from walk rounds on one product with web and phone apps. When an agent could not run a step, common reasons were a list too long to finish, missing test data and a switch left off, so the skill starts with preparation.

It is a guide only: it runs nothing by itself and holds no ports or accounts. Keep those in your project. It pairs with [`browse/`](../../browse/) and [`emu/`](../../emu/) in this toolkit.
