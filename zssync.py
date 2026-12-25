#!/usr/bin/env python3
"""ZsSync entry point (1.2.2).

``--version`` and ``--action pin|free|sync|share|unshare <path>...`` run fully
headless: PyQt6 is not even imported, let alone a QApplication created
(Nemo right-click actions call this). The GUI (``--background``/``--minimized``,
``--wizard``, or no arguments) is imported lazily from zssync_app.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

CLI_ACTIONS = ("pin", "free", "sync", "share", "unshare")


def _run_cli_action(action: str, file_paths: list[str]) -> int:
    if action not in CLI_ACTIONS or not file_paths:
        print("Usage: zssync --action pin|free|sync|share|unshare <path>...",
              file=sys.stderr)
        return 2
    import zssync_core as core
    try:
        import zssync_sync as sync_mod
    except Exception:
        sync_mod = None
    paths = core.Paths()
    paths.ensure_private_dirs()
    settings = core.load_settings(paths)
    lang = core.resolve_language(settings.language)

    def translate(key, **fmt):
        # Reuse the app's fallback table without importing Qt: it lives in
        # zssync_app, so here we only use core.tr plus the key itself.
        text = core.tr(lang, key)
        if fmt:
            try:
                return text.format(**fmt)
            except (KeyError, IndexError, ValueError):
                return text
        return text

    if sync_mod is None or not hasattr(sync_mod, "cli_action"):
        print(translate("err_generic"), file=sys.stderr)
        return 1
    # cli_action itself confirms share/unshare (audit 25);
    # no dialog tool means refusal there, not a silent public link.
    try:
        messages = sync_mod.cli_action(action, file_paths, paths, settings)
    except core.ZsSyncError as exc:
        fmt = dict(exc.fmt)
        fmt.pop("log", None)
        print(translate(exc.key, **fmt), file=sys.stderr)
        return 1
    except Exception:
        print(translate("err_generic"), file=sys.stderr)
        return 1
    # cli_action reports unknown paths as messages (operational failures
    # raise); an unknown path is still an error for the exit code.
    unknown = {translate("err_unknown_path", path=str(Path(p).expanduser()))
               for p in file_paths}
    failed = False
    for message in messages or []:
        if message in unknown:
            print(message, file=sys.stderr)
            failed = True
        else:
            print(message)
    if action == "share" and not failed:
        # From Nemo, stdout goes nowhere: put the link on the
        # clipboard and warn (public link + revoke path) by
        # notification. Both are best effort and reported honestly.
        urls = [m for m in (messages or [])
                if m.startswith(("https://", "http://"))]
        if urls and hasattr(sync_mod, "copy_to_clipboard"):
            copied = sync_mod.copy_to_clipboard(urls[-1])
            print(translate("share_copied" if copied
                            else "share_not_copied"))
            if hasattr(sync_mod, "notify_share_created"):
                sync_mod.notify_share_created(settings, lang, copied)
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    args = argv[1:]
    if "--version" in args:
        import zssync_core as core
        print(f"ZsSync {core.__version__}")
        return 0
    if "--action" in args:
        index = args.index("--action")
        action = args[index + 1] if index + 1 < len(args) else ""
        return _run_cli_action(action, args[index + 2:])
    from zssync_app import main as app_main
    return app_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
