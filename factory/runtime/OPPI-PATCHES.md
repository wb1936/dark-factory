# Oppi in FOUNDRY seats

Source: https://github.com/huggingface/oppi at 0448f03, loaded by every seat as a Pi package.
It replaces Pi's bash/read/edit/write tools and the system prompt (about 230 tokens; it tells the model no one will
answer questions and to prefer the task's own facts). That prompt is a standing instruction and is disclosed in FACTORY.md.

Local commit on top (Windows hosts only):
- `windowsHide: true` on the bash child, so detached shells open no console window.
- Abort also stops the shell process itself, because Windows has no POSIX process groups.

Seat environment: Git's bash precedes System32 on PATH (System32\bash.exe is the WSL launcher), and
OPPI_OUTPUT_DIR points into the seat's own temp folder.
