GOAL: Present a natural, authentic developer walkthrough of the Track 1 CLI pipeline and Harbor v0.25.0 Docker validation inside VS Code + PowerShell (no web frontend, no flashy AI graphics).
OUTPUT: HyperFrames, 1920 x 1080, 30 fps
TIME: 32s x 30 fps = 960 frames (calm SFX ticks at low volume; no BGM)
LOOK: VS Code Dark+ authentic workspace: editor ground #1E1E1E, terminal/sidebar #181818, active tab #252526, status bar #007ACC, border #2B2B2B, primary text #E5E7EB, muted #9CA3AF, pass green #4ADE80, diff red #F87171, command blue #60A5FA;
      mono face JetBrains Mono / Space Mono at 28px-30px; UI face Inter at 28px.
OBJECTS: Authentic VS Code window with Explorer sidebar (task_factory/, generated_tasks/, run_pipeline.bat), Editor pane (real CLI, instruction.md, solution.patch, task.toml), and integrated PowerShell terminal running real observed commands.
MOTION: Natural deterministic typing reveal on commands, line-by-line terminal log streaming (60ms-120ms per line), crisp tab switch (0.12s), zero bounce, zero floating cards, zero glow.
SHOTS:
  1. [0-195 | 0.0s-6.5s] scene_analyze: PowerShell runs .\run_pipeline.bat analyze -> outputs real pallets/click @ cf19179e AST & 2459-test inventory while Editor shows task_factory/repo_analyzer.py.
  2. [195-450 | 6.5s-15.0s] scene_generate: PowerShell runs task_factory generate -> streams real planning and all 5 verified task summaries (nop=0.0, oracle=1.0, AST mutants killed).
  3. [450-675 | 15.0s-22.5s] scene_inspect: Editor opens generated_tasks/click__choice_case_insensitive_flag/instruction.md alongside solution/solution.patch verbatim diff; terminal verifies Harbor lint + git apply --check.
  4. [675-960 | 22.5s-32.0s] scene_docker: PowerShell runs harbor run -a nop (Reward 0.0) and harbor run -a oracle (Reward 1.0, 2434 regression passed), ending on .\run_pipeline.bat validate showing all 5 PASS lines and holding 2.5s.
BANNED: marketing slogans, big hero stamps, risograph cards, neon glow, purple gradients, glassmorphism, fake web UI, bounce animations.
QA: f0 (VS Code + PowerShell already open and active), f120 (analyze output legible), f330 (all 5 generated tasks visible in terminal), f540 (verbatim instruction.md + solution.patch diff), f870 (Docker 0.0 -> 1.0 + 5 PASS lines legible), plus 360px phone check.
