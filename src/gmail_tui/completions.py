"""Shell completions, for `gmail-tui --completions bash` and the like."""

COMMANDS = {
    "doctor": "check that everything works",
    "backup": "save settings, rules, drafts and calendar to a file",
    "restore": "bring back what a backup file has",
}
OPTIONS = {
    "--demo": "try the app with a made-up mailbox",
    "--init-config": "write a config file you can edit",
    "--install-desktop": "add gmail-tui to the app launcher",
    "--remove-desktop": "take gmail-tui out of the app launcher",
    "--mcp-setup": "add the mail tools to Claude Code",
    "--completions": "print completions for a shell",
    "--version": "show the version",
    "--help": "show help",
}
SHELLS = ("bash", "zsh", "fish")


def script(shell: str) -> str:
    return {"bash": _bash, "zsh": _zsh, "fish": _fish}[shell]()


def _bash() -> str:
    return f"""\
_gmail_tui() {{
    local word=${{COMP_WORDS[COMP_CWORD]}}
    COMPREPLY=()
    case ${{COMP_WORDS[1]}} in
        doctor) COMPREPLY=($(compgen -W "--network --help" -- "$word")); return ;;
        backup|restore)
            if [[ $COMP_CWORD -gt 1 ]]; then
                compopt -o default
                [[ $word == -* ]] && COMPREPLY=($(compgen -W "--yes --help" -- "$word"))
                return
            fi ;;
        --completions) COMPREPLY=($(compgen -W "{' '.join(SHELLS)}" -- "$word")); return ;;
    esac
    [[ $COMP_CWORD -eq 1 ]] && COMPREPLY=($(compgen -W "{' '.join([*COMMANDS, *OPTIONS])}" -- "$word"))
}}
complete -F _gmail_tui gmail-tui
"""


def _zsh() -> str:
    first = "\n".join(f"        '{name}:{text}'" for name, text in {**COMMANDS, **OPTIONS}.items())
    return f"""\
#compdef gmail-tui
_gmail_tui() {{
    local -a first
    first=(
{first}
    )
    if (( CURRENT == 2 )); then
        _describe 'command' first
        return
    fi
    case $words[2] in
        doctor) compadd -- --network --help ;;
        backup|restore) _files; compadd -- --yes --help ;;
        --completions) compadd {' '.join(SHELLS)} ;;
    esac
}}
compdef _gmail_tui gmail-tui
"""


def _fish() -> str:
    lines = ["complete -c gmail-tui -f"]
    lines += [f"complete -c gmail-tui -n __fish_use_subcommand -a {n} -d '{t}'" for n, t in COMMANDS.items()]
    for name, text in OPTIONS.items():
        more = f" -x -a '{' '.join(SHELLS)}'" if name == "--completions" else ""
        lines.append(f"complete -c gmail-tui -n __fish_use_subcommand -l {name[2:]}{more} -d '{text}'")
    lines += [
        "complete -c gmail-tui -n '__fish_seen_subcommand_from doctor' -l network"
        " -d 'also connect to the mail servers'",
        "complete -c gmail-tui -n '__fish_seen_subcommand_from backup restore' -F",
        "complete -c gmail-tui -n '__fish_seen_subcommand_from backup restore' -l yes"
        " -d 'answer yes to questions'",
    ]
    return "\n".join(lines) + "\n"
