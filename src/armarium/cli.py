"""Command-line adapters for creating and validating vaults and records."""

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from jsonschema.exceptions import SchemaError

from armarium.add import add_campaign
from armarium.changes import report_changes
from armarium.clue import add_clue
from armarium.content import add_content
from armarium.delete import delete
from armarium.extensions import (
    content_subtypes,
    enable_extension,
    remove_extension,
    update_extension,
)
from armarium.find import find_records
from armarium.handout import handout
from armarium.illustrate import CANDIDATE_DIRECTORY, COUNT, generate, ingest, prompt
from armarium.init import init_vault
from armarium.layout import LAYOUT_DIRECTORY, OVERRIDES
from armarium.lib import SUBTYPES, find_vault, select_vault
from armarium.logging import configure_logging, logger
from armarium.merge import merge
from armarium.note import add_note
from armarium.painters import ALL, PAINTERS
from armarium.player import add_player
from armarium.relink import Refused, RelinkPlan
from armarium.rename import rename
from armarium.session import add_session
from armarium.style import ART_DIRECTORY, MAX_BYTES, MAX_EDGE, STYLE_DIRECTORY
from armarium.trace import trace_outbound, trace_record
from armarium.transcribe import (
    DEFAULT_LANGUAGE,
    DEFAULT_MIN_REPEATS,
    DEFAULT_MODEL,
    DEFAULT_MODEL_DIR,
    DEFAULT_VAD_MODEL,
    MODEL_DIR_ENV,
    MODEL_ENV,
    VAD_MODEL_ENV,
    environment_default,
    transcribe,
)
from armarium.transcript import add_transcript
from armarium.update import DESCRIPTIONS, PENDING, update_vault
from armarium.validate import validate


def _frontmatter_json(value: str) -> dict[str, object]:
    """Parse a strict JSON object, rejecting duplicate keys and nonfinite numbers."""

    def pairs(items: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, item in items:
            if key in result:
                raise ValueError(f"duplicate frontmatter key: {key}")
            result[key] = item
        return result

    def constant(value: str) -> object:
        raise ValueError(f"invalid JSON constant: {value}")

    try:
        data = json.loads(value, object_pairs_hook=pairs, parse_constant=constant)
        if not isinstance(data, dict):
            raise ValueError("frontmatter must be a JSON object")
        json.dumps(data, allow_nan=False)
        return data
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _jobs(value: str) -> int:
    """Parse a worker-process count of at least one."""
    try:
        jobs = int(value)
    except ValueError:
        jobs = 0
    if jobs < 1:
        raise argparse.ArgumentTypeError("jobs must be a whole number of at least 1")
    return jobs


def _positive(value: str) -> int:
    """Parse a size of at least one."""
    try:
        size = int(value)
    except ValueError:
        size = 0
    if size < 1:
        raise argparse.ArgumentTypeError("must be a whole number of at least 1")
    return size


def _mark(value: str) -> dict[str, str]:
    """Parse a mark given as FIELD=TEXT."""
    field, equals, text = value.partition("=")
    if not equals:
        raise argparse.ArgumentTypeError(f"{value!r} is not FIELD=TEXT")
    return {"field": field, "text": text}


def _min_repeats(value: str) -> int:
    """Parse a repeat count of at least two."""
    try:
        repeats = int(value)
    except ValueError:
        repeats = 0
    if repeats < 2:
        raise argparse.ArgumentTypeError(
            "min-repeats must be a whole number of at least 2"
        )
    return repeats


def _subtype_choices(argv: Sequence[str] | None) -> tuple[tuple[str, ...] | None, str]:
    """Select Content subtypes for `add content` from the vault it targets.

    The vault is the one named by --vault, otherwise the one containing the
    current directory. Its enabled extensions may add subtypes to the core set.

    Args:
        argv: Arguments without the executable name, or None to read sys.argv.

    Returns:
        tuple[tuple[str, ...] | None, str]: The permitted subtypes and a note
            for the help text. Other commands, and add content outside a vault,
            get the core subtypes. When the vault's extensions cannot be loaded
            the choices are None, so creation reports the underlying error.
    """
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments[:2] != ["add", "content"]:
        return SUBTYPES, ""
    options = argparse.ArgumentParser(add_help=False, exit_on_error=False)
    options.add_argument("--vault", type=Path)
    try:
        root = select_vault(options.parse_known_args(arguments[2:])[0].vault)
    except argparse.ArgumentError, OSError, ValueError:
        return SUBTYPES, "; enabled extensions may add others"
    try:
        return content_subtypes(root), " (core subtypes and enabled extensions)"
    except (OSError, ValueError, SchemaError, RecursionError) as exc:
        return None, f"; cannot read the vault's extensions: {exc}"


def _relink(
    command: str, path: Path, plan: Callable[[], RelinkPlan], *, dry_run: bool
) -> None:
    """Run a relinking command: plan it, make or show its changes, and report.

    Args:
        command: The command's name, for an error.
        path: The record it acts on, for an error.
        plan: Works out the command's changes.
        dry_run: Show the changes without making them.

    Raises:
        SystemExit: The command refused or failed; its details are printed
            first.
    """
    try:
        planned = plan()
        applied = planned.files.apply(dry_run=dry_run)
    except (OSError, ValueError) as exc:
        for line in exc.details if isinstance(exc, Refused) else []:
            print(line)
        logger.error("Cannot %s %s: %s", command, path, exc)
        sys.exit(1)
    planned.report(applied, dry_run=dry_run)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse command arguments separately from command execution.

    Args:
        argv: Arguments without the executable name, or None to read sys.argv.

    Returns:
        argparse.Namespace: Selected command and its paths and options.

    Raises:
        SystemExit: Argparse exits with 0 for help or 2 for invalid arguments.
    """
    parser = argparse.ArgumentParser(prog="armarium")
    commands = parser.add_subparsers(dest="command", required=True)
    initialize = commands.add_parser(
        "init",
        help="create and validate a vault from the starter vault",
        description=(
            "Create and validate a single-campaign vault at a new path. Missing "
            "parent directories are created. Use --force to replace an existing directory."
        ),
    )
    initialize.add_argument("path", type=Path, help="new vault directory")
    initialize.add_argument(
        "--force",
        action="store_true",
        help="replace an existing directory and all its contents; refuse files and symlinks",
    )
    initialize.add_argument(
        "--extension",
        action="append",
        default=[],
        help="extension to enable throughout the vault; repeat for multiple (default: none)",
    )
    extension = commands.add_parser(
        "extension", help="manage optional vault extensions"
    )
    extensions = extension.add_subparsers(dest="extension_action", required=True)
    for action, description in (
        ("enable", "install an extension into a vault"),
        ("update", "replace an extension with the current Armarium version"),
        ("remove", "remove an extension and its installed files"),
    ):
        command = extensions.add_parser(action, help=description)
        command.add_argument("name", help="extension identifier")
        if action == "update":
            command.add_argument(
                "--allow-downgrade",
                action="store_true",
                help="allow replacement by an older Armarium version",
            )
        command.add_argument(
            "--vault",
            type=Path,
            help="vault root (default: discovered from the current directory)",
        )
    refresh = commands.add_parser(
        "update",
        help="bring the vault's copies of Armarium files up to date",
        description=(
            "Update the files Armarium copied into the vault to the running "
            "Armarium's, keeping the vault's own changes and merging them where "
            "both changed. Validates the vault afterward."
        ),
    )
    refresh.add_argument(
        "--vault",
        type=Path,
        help="vault root (default: discovered from the current directory)",
    )
    refresh.add_argument(
        "--dry-run",
        action="store_true",
        help="report the changes without making them",
    )
    refresh.add_argument(
        "--allow-downgrade",
        action="store_true",
        help="allow updating a vault or extension last updated by a newer Armarium",
    )
    refresh.add_argument(
        "--extensions",
        action="store_true",
        help="also replace out-of-date installed extensions with their current files",
    )
    add = commands.add_parser("add", help="add to an existing vault")
    additions = add.add_subparsers(dest="addition", required=True)
    campaign = additions.add_parser("campaign", help="create a new campaign")
    content = additions.add_parser("content", help="create a Content record")
    player = additions.add_parser("player", help="create a Player record")
    note = additions.add_parser("note", help="create a Note record")
    session = additions.add_parser("session", help="create a Session record")
    clue = additions.add_parser("clue", help="create a Clue record")
    transcript = additions.add_parser(
        "transcript", help="create a Transcript for an existing Session"
    )
    for addition, create in (
        (campaign, add_campaign),
        (content, add_content),
        (player, add_player),
        (note, add_note),
        (session, add_session),
        (clue, add_clue),
        (transcript, add_transcript),
    ):
        addition.set_defaults(create=create)
        addition.add_argument(
            "--vault",
            type=Path,
            help="vault root (default: discovered from the current directory)",
        )
    for addition in (content, player, note):
        addition.add_argument("name", help="record name without .md")
    for addition, shared in (
        (content, ", or shared content"),
        (player, ""),
        (note, ", or shared notes"),
        (session, ""),
        (clue, ""),
    ):
        addition.add_argument(
            "--campaign",
            type=int,
            help=f"campaign number within vault (default: current campaign directory{shared})",
        )
    for addition, description in (
        (campaign, "positive campaign number"),
        (session, "session number from 1 to 999"),
        (clue, "clue number from 1 to 9999"),
    ):
        addition.add_argument(
            "--number",
            type=int,
            help=f"{description} (default: largest existing number + 1)",
        )
    subtypes, origin = _subtype_choices(argv)
    content.add_argument(
        "--subtype", required=True, choices=subtypes, help=f"Content subtype{origin}"
    )
    for addition in (content, player, note, session, clue, transcript):
        fields = addition.add_mutually_exclusive_group()
        fields.add_argument(
            "--frontmatter",
            type=_frontmatter_json,
            metavar="JSON",
            help="JSON object merged into template fields (default: template values)",
        )
        fields.add_argument(
            "--frontmatter-file",
            type=Path,
            metavar="PATH",
            help="UTF-8 JSON object file merged into template fields",
        )
    transcript.add_argument(
        "session", help="unambiguous Session name or vault-relative path"
    )
    transcript.add_argument(
        "--body-file",
        type=Path,
        required=True,
        help="UTF-8 Markdown file containing transcript body",
    )
    find = commands.add_parser(
        "find",
        help="find records by name or alias",
        description=(
            "List the records whose filename or one of whose aliases is a name, "
            "ignoring case: records with that name, then records with that alias. "
            "Each line holds the record's path, type, match kind and summary, "
            "separated by tabs. Exits with 1 when no record has the name or alias."
        ),
    )
    find.add_argument("name", help="record name or alias, without a path or .md")
    find.add_argument(
        "--campaign",
        type=int,
        help=(
            "only list shared records and this campaign's (default: every "
            "campaign's records)"
        ),
    )
    find.add_argument(
        "--vault",
        type=Path,
        help="vault root (default: discovered from the current directory)",
    )
    trace = commands.add_parser(
        "trace",
        help="list the links to a file, or from a record",
        description=(
            "List every link to one file from the vault's records or, with "
            "--outbound, every link from one record to other files. Each line "
            "holds the other file's path, the frontmatter field or body headings "
            "where the link sits, and its line number, separated by tabs. "
            "Use armarium find to get a record's path from its name."
        ),
    )
    trace.add_argument(
        "--outbound",
        action="store_true",
        help="list the files the record links to, not the records that link to it",
    )
    trace.add_argument(
        "path",
        type=Path,
        help="record or asset to trace; with --vault, relative to the vault root",
    )
    trace.add_argument(
        "--vault",
        type=Path,
        help="vault root (default: discovered from the path)",
    )
    renaming = commands.add_parser(
        "rename",
        help="rename a record and rewrite the links to it",
        description=(
            "Rename a record in its folder and rewrite every link to it, then "
            "validate the records that changed. Each line of output holds a "
            "changed file's path, the frontmatter field or body headings where a "
            "link sits, its line number and the change, separated by tabs."
        ),
    )
    renaming.add_argument(
        "path",
        type=Path,
        help="record to rename; with --vault, relative to the vault root",
    )
    renaming.add_argument("name", help="new name, without a path or .md")
    renaming.add_argument(
        "--alias",
        action="store_true",
        help=(
            "keep the old name as an alias, and as the display text of links "
            "that have none"
        ),
    )
    renaming.add_argument(
        "--dry-run",
        action="store_true",
        help="list the changes without making them",
    )
    renaming.add_argument(
        "--vault",
        type=Path,
        help="vault root (default: discovered from the path)",
    )
    merging = commands.add_parser(
        "merge",
        help="merge a record into another and repoint the links to it",
        description=(
            "Merge one record into another of the same type and subtype: "
            "combine their frontmatter and bodies, repoint every link to the "
            "first record at the second and delete the first. Where the records "
            "disagree, list each conflict and change nothing. Each line of "
            "output holds a changed file's path, the frontmatter field or body "
            "headings where a link sits, its line number and the change, "
            "separated by tabs."
        ),
    )
    merging.add_argument(
        "--from",
        dest="source",
        metavar="SOURCE",
        type=Path,
        required=True,
        help="record to merge in and delete; with --vault, relative to the vault root",
    )
    merging.add_argument(
        "--into",
        dest="target",
        metavar="TARGET",
        type=Path,
        required=True,
        help="record to merge it into; with --vault, relative to the vault root",
    )
    merging.add_argument(
        "--dry-run",
        action="store_true",
        help="list the changes without making them",
    )
    merging.add_argument(
        "--vault",
        type=Path,
        help="vault root (default: discovered from the paths)",
    )
    deleting = commands.add_parser(
        "delete",
        help="delete a record, refusing while links to it remain",
        description=(
            "Delete a record. While links to it remain, list them as armarium "
            "trace does and change nothing, unless --unlink is given. Each line "
            "of output holds a changed file's path, the frontmatter field or "
            "body headings where a link sits, its line number and the change, "
            "separated by tabs."
        ),
    )
    deleting.add_argument(
        "path",
        type=Path,
        help="record to delete; with --vault, relative to the vault root",
    )
    deleting.add_argument(
        "--unlink",
        action="store_true",
        help=(
            "remove the links to the record: body links become plain text, "
            "Appearances items naming it go, frontmatter links leave their "
            "lists or become null"
        ),
    )
    deleting.add_argument(
        "--dry-run",
        action="store_true",
        help="list the changes without making them",
    )
    deleting.add_argument(
        "--vault",
        type=Path,
        help="vault root (default: discovered from the path)",
    )
    illustration = commands.add_parser(
        "illustrate", help="illustrate a record with a picture"
    )
    stages = illustration.add_subparsers(dest="stage", required=True)
    request = stages.add_parser(
        "prompt",
        help="print what an image model is told to paint a record's picture",
        description=(
            "Print the prompt for a record's picture: a preamble, the "
            "record's name, its rules callout and its visual field. The "
            "preamble is the --preamble file's text, or else the text of the "
            f"style named, or of the one in {STYLE_DIRECTORY}/ that illustrates "
            "the record's type, if any."
        ),
    )
    paint = stages.add_parser(
        "generate",
        help="paint candidate pictures for a record with an image model",
        description=(
            "Send a prompt, such as illustrate prompt prints, to an image model "
            f"and write the candidates it paints to {CANDIDATE_DIRECTORY}/ as "
            "NAME-1.png, NAME-2.png and so on, NAME the record's. A style, the "
            f"one named or else the one in {STYLE_DIRECTORY}/ that illustrates "
            "the record's type, supplies the ground and replaces the defaults "
            "below with its own. Prints each candidate's path."
        ),
    )
    picture = stages.add_parser(
        "ingest",
        help="take a picture into the vault as a record's image",
        description=(
            "Take a picture into the vault's assets/ as a WebP, trimmed of "
            "plain borders and shrunk until it fits the size budget, and set "
            "the record's image field to its path. A style, the one named or "
            f"else the one in {STYLE_DIRECTORY}/ that illustrates the record's "
            "type, replaces the defaults below with its own. Prints the "
            "image's path, then validates the record."
        ),
    )
    for stage in (request, paint, picture):
        stage.add_argument(
            "record",
            type=Path,
            help="record to illustrate; with --vault, relative to the vault root",
        )
    picture.add_argument(
        "picture", type=Path, help="picture to take in, in any common format"
    )
    text = request.add_mutually_exclusive_group()
    for group in (text, paint, picture):
        group.add_argument(
            "--style",
            metavar="NAME",
            help=(
                f"style in {STYLE_DIRECTORY}/ to use (default: the one that "
                "illustrates the record's type, if any)"
            ),
        )
    text.add_argument(
        "--preamble",
        type=Path,
        metavar="FILE",
        help="text file to open the prompt with, in place of a style's text",
    )
    request.add_argument(
        "--visual",
        metavar="TEXT",
        help="art direction to use in place of the record's visual field",
    )
    paint.add_argument(
        "--prompt",
        required=True,
        metavar="FILE",
        help="file holding the prompt, or - to read it from standard input",
    )
    paint.add_argument(
        "--reference",
        action="append",
        type=Path,
        dest="references",
        metavar="IMAGE",
        help="image to send to show the style; repeatable (default: none)",
    )
    paint.add_argument(
        "--sample",
        type=_positive,
        metavar="N",
        help="references to draw at random for each candidate (default: all)",
    )
    paint.add_argument(
        "--count",
        type=_positive,
        default=COUNT,
        metavar="N",
        help=f"candidates to paint with each model (default: {COUNT})",
    )
    paint.add_argument(
        "--model",
        action="append",
        dest="models",
        help=(
            f"image model to paint with; repeatable, and {ALL} is each of "
            f"{', '.join(painter.default_model for painter in PAINTERS)} "
            "whose key is set (default: the first of those)"
        ),
    )
    paint.add_argument(
        "--overwrite", action="store_true", help="replace the record's candidates"
    )
    for stage in (request, paint, picture):
        stage.add_argument(
            "--vault",
            type=Path,
            help="vault root (default: discovered from the record)",
        )
    where = picture.add_mutually_exclusive_group()
    where.add_argument(
        "--directory",
        metavar="DIR",
        help=(
            "vault-relative folder inside assets/ to write NAME.webp into, NAME "
            f"the record's (default: {ART_DIRECTORY})"
        ),
    )
    where.add_argument(
        "-o",
        "--output",
        help=(
            "vault-relative .webp path inside assets/ to write (default: "
            "NAME.webp in the directory, NAME the record's)"
        ),
    )
    picture.add_argument(
        "--max-bytes",
        type=_positive,
        help=f"largest image to write, in bytes (default: {MAX_BYTES})",
    )
    picture.add_argument(
        "--max-edge",
        type=_positive,
        help=f"largest long edge to write, in pixels (default: {MAX_EDGE})",
    )
    picture.add_argument(
        "--opacity",
        action=argparse.BooleanOptionalAction,
        help=(
            "store a monochrome drawing on white as black opacity on a "
            "transparent ground (default: off)"
        ),
    )
    picture.add_argument(
        "--overwrite", action="store_true", help="replace an existing image file"
    )
    printing = commands.add_parser(
        "handout",
        help="print records as player handouts in a PDF",
        description=(
            "Print each record on a page of its own, in the order given, in one "
            "PDF: its name, the text of one of its callouts and its picture. A "
            f"layout, the one named or else the one in {LAYOUT_DIRECTORY}/ that "
            "prints the record's type, chooses the callout and sets the page, "
            "the font and the picture's share; the text takes the largest size "
            "at which it fits. Prints the PDF's path. Changes no record."
        ),
    )
    printing.add_argument(
        "records",
        nargs="+",
        type=Path,
        metavar="RECORD",
        help="record to print; with --vault, relative to the vault root",
    )
    printing.add_argument(
        "-o",
        "--output",
        required=True,
        type=Path,
        help="PDF to write, relative to the current directory",
    )
    printing.add_argument(
        "--layout",
        metavar="NAME",
        help=(
            f"layout in {LAYOUT_DIRECTORY}/ to print every record in (default: "
            "the one that prints each record's type, if any)"
        ),
    )
    printing.add_argument(
        "--overwrite", action="store_true", help="replace an existing PDF"
    )
    overriding = printing.add_argument_group(
        "layout fields", "set a field of every record's layout in place of its own"
    )
    for name, (kind, meaning) in OVERRIDES.items():
        flag = "--" + name.replace("_", "-")
        dest = f"override_{name}"
        if kind == "switch":
            overriding.add_argument(
                flag,
                action=argparse.BooleanOptionalAction,
                dest=dest,
                default=argparse.SUPPRESS,
                help=meaning,
            )
        elif kind == "mark":
            overriding.add_argument(
                flag,
                type=_mark,
                dest=dest,
                default=argparse.SUPPRESS,
                metavar="FIELD=TEXT",
                help=meaning,
            )
            overriding.add_argument(
                f"--no-{name}",
                action="store_const",
                const=None,
                dest=dest,
                default=argparse.SUPPRESS,
                help=f"print no {name}",
            )
        else:
            overriding.add_argument(
                flag,
                type=float if kind == "number" else str,
                dest=dest,
                default=argparse.SUPPRESS,
                metavar="N" if kind == "number" else "TEXT",
                help=meaning,
            )
    printing.add_argument(
        "--vault",
        type=Path,
        help="vault root (default: discovered from the first record)",
    )
    recording = commands.add_parser(
        "transcribe",
        help="transcribe a recording to raw text with whisper.cpp",
        description=(
            "Transcribe a recording with whisper.cpp to NAME.raw.txt, then collapse "
            "the runs of repeated lines that speech-to-text emits into NAME.txt. "
            "Given a .txt file of raw transcript text, only collapse it, into "
            "NAME.collapsed.txt. Prints the collapsed file's path. Changes no "
            "source, replaces no file and creates no Transcript record. Arguments "
            "after -- are passed to whisper-cli."
        ),
    )
    recording.add_argument(
        "source",
        type=Path,
        help="recording (.flac, .mp3, .ogg or .wav) or raw transcript text (.txt)",
    )
    recording.add_argument(
        "-o",
        "--output",
        type=Path,
        help=(
            "collapsed .txt file to write (default: NAME.txt beside a recording, "
            "NAME.collapsed.txt beside a text file)"
        ),
    )
    recording.add_argument(
        "--model",
        default=environment_default(MODEL_ENV, DEFAULT_MODEL),
        help=(
            "Whisper ggml model file or filename "
            f"(default: ${MODEL_ENV}, else {DEFAULT_MODEL})"
        ),
    )
    recording.add_argument(
        "--vad-model",
        default=environment_default(VAD_MODEL_ENV, DEFAULT_VAD_MODEL),
        help=(
            "voice-detection ggml model file or filename "
            f"(default: ${VAD_MODEL_ENV}, else {DEFAULT_VAD_MODEL})"
        ),
    )
    recording.add_argument(
        "--model-dir",
        type=Path,
        default=environment_default(MODEL_DIR_ENV, str(DEFAULT_MODEL_DIR)),
        help=(
            "directory for downloaded models "
            f"(default: ${MODEL_DIR_ENV}, else ~/.cache/whisper-cpp)"
        ),
    )
    recording.add_argument(
        "--language",
        default=DEFAULT_LANGUAGE,
        help=f"spoken language code (default: {DEFAULT_LANGUAGE})",
    )
    recording.add_argument(
        "--min-repeats",
        type=_min_repeats,
        default=DEFAULT_MIN_REPEATS,
        help=(
            "fewest consecutive copies of a line collapsed as a loop "
            f"(default: {DEFAULT_MIN_REPEATS})"
        ),
    )
    recording.add_argument(
        "--loose",
        action="store_true",
        help="loosen voice detection to keep quieter speech",
    )
    command = commands.add_parser(
        "validate",
        help="validate a Markdown file or directory",
        description=(
            "Validate a Markdown file, or all Markdown files within a directory, "
            "checking schemas, links and record context. Excludes files outside valid "
            "Obsidian vaults; single-file mode will fail if outside a vault."
        ),
    )
    command.add_argument(
        "path", type=Path, help="Markdown file or directory to validate"
    )
    command.add_argument("--vault", type=Path, help="explicit vault directory")
    command.add_argument(
        "--jobs",
        type=_jobs,
        help=(
            "worker processes for validating a directory (default: one per "
            "500 records, up to one per CPU)"
        ),
    )
    arguments = list(sys.argv[1:] if argv is None else argv)
    whisper_args: list[str] = []
    if arguments[:1] == ["transcribe"] and "--" in arguments:
        split = arguments.index("--")
        arguments, whisper_args = arguments[:split], arguments[split + 1 :]
    args = parser.parse_args(arguments)
    if args.command == "transcribe":
        args.whisper_args = whisper_args
    if args.command == "add":
        path = vars(args).pop("frontmatter_file", None)
        if path is not None:
            try:
                args.frontmatter = _frontmatter_json(
                    path.expanduser().read_text(encoding="utf-8")
                )
            except (OSError, UnicodeError, argparse.ArgumentTypeError) as exc:
                parser.error(f"cannot read frontmatter from {path}: {exc}")
        for option in ("number", "campaign"):
            value = getattr(args, option, None)
            if value is not None and value < 1:
                parser.error(f"--{option} must be positive")
        if args.addition == "session" and args.number is not None and args.number > 999:
            parser.error("--number must be between 1 and 999")
        if args.addition == "clue" and args.number is not None and args.number > 9999:
            parser.error("--number must be between 1 and 9999")
    return args


def main() -> None:
    """Run the selected command and log its result.

    Raises:
        SystemExit: Status 1 when creation fails, files fail validation,
            find matches nothing, trace cannot locate its file, rename cannot
            rename, merge or delete refuses, a changed record fails validation,
            transcribe cannot write its text or illustrate cannot take its
            picture in.
            Creation reports validation warnings and errors; validate also reports
            informational diagnostics and coverage counts. Argument parsing
            exits with 0 for help or 2 for usage errors.
    """
    args = parse_args()
    configure_logging()
    if args.command == "find":
        try:
            matches = find_records(args.name, args.vault, campaign=args.campaign)
        except (OSError, ValueError) as exc:
            logger.error("Cannot find %s: %s", args.name, exc)
            sys.exit(1)
        for match in matches:
            print(match.line)
        if not matches:
            logger.info("No records match %s", args.name)
            sys.exit(1)
        return
    if args.command == "trace":
        try:
            unresolved: list[str] = []
            if args.outbound:
                target, references, unresolved = trace_outbound(args.path, args.vault)
            else:
                target, references = trace_record(args.path, args.vault)
        except (OSError, ValueError) as exc:
            logger.error("Cannot trace %s: %s", args.path, exc)
            sys.exit(1)
        for reference in references:
            print(reference.text)
        for problem in unresolved:
            logger.warning("%s: %s", target, problem)
        logger.info(
            "%s %s %s %s",
            len(references),
            "link" if len(references) == 1 else "links",
            "from" if args.outbound else "to",
            target,
        )
        return
    if args.command == "rename":
        _relink(
            "rename",
            args.path,
            lambda: rename(args.path, args.name, args.vault, alias=args.alias),
            dry_run=args.dry_run,
        )
        return
    if args.command == "merge":
        _relink(
            "merge",
            args.source,
            lambda: merge(source=args.source, target=args.target, vault=args.vault),
            dry_run=args.dry_run,
        )
        return
    if args.command == "delete":
        _relink(
            "delete",
            args.path,
            lambda: delete(args.path, args.vault, unlink=args.unlink),
            dry_run=args.dry_run,
        )
        return
    if args.command == "illustrate" and args.stage == "prompt":
        try:
            text = prompt(
                args.record,
                args.vault,
                style=args.style,
                preamble=args.preamble,
                visual=args.visual,
            )
        except (OSError, ValueError) as exc:
            logger.error("Cannot illustrate %s: %s", args.record, exc)
            sys.exit(1)
        print(text)
        return
    if args.command == "illustrate" and args.stage == "generate":
        try:
            text = (
                sys.stdin.read()
                if args.prompt == "-"
                else Path(args.prompt).read_text(encoding="utf-8-sig")
            )
            generation = generate(
                args.record,
                text,
                args.vault,
                style=args.style,
                references=args.references,
                sample=args.sample,
                count=args.count,
                models=args.models,
                overwrite=args.overwrite,
            )
        except (OSError, ValueError) as exc:
            logger.error("Cannot illustrate %s: %s", args.record, exc)
            sys.exit(1)
        if generation.style is not None:
            logger.info("Used style %s", generation.style)
        for note in generation.omitted:
            logger.warning("Left out reference %s", note)
        for candidate in generation.candidates:
            drawn = ", ".join(candidate.references)
            logger.info(
                "%s: painted with %s%s",
                candidate.path.name,
                candidate.model,
                f" from {drawn}" if drawn else "",
            )
            print(candidate.path)
        return
    if args.command == "handout":
        try:
            printed = handout(
                args.records,
                args.output,
                args.vault,
                layout=args.layout,
                overrides={
                    name.removeprefix("override_"): value
                    for name, value in vars(args).items()
                    if name.startswith("override_")
                },
                overwrite=args.overwrite,
            )
        except (OSError, ValueError) as exc:
            logger.error("Cannot print the handout: %s", exc)
            sys.exit(1)
        for page in printed.pages:
            picture = (
                "no picture" if page.picture is None else f"picture {page.picture}in"
            )
            logger.info(
                "%s: layout %s, text %spt, %s",
                page.record,
                page.layout or "defaults",
                f"{page.text_size:g}",
                picture,
            )
            for note in page.notes:
                logger.warning("%s: %s", page.record, note)
        print(printed.output)
        return
    if args.command == "transcribe":
        try:
            transcription = transcribe(
                args.source,
                args.output,
                model=args.model,
                vad_model=args.vad_model,
                model_dir=args.model_dir,
                language=args.language,
                min_repeats=args.min_repeats,
                extra_args=args.whisper_args,
                loose=args.loose,
            )
        except (OSError, ValueError) as exc:
            logger.error("Cannot transcribe %s: %s", args.source, exc)
            sys.exit(1)
        if transcription.raw is not None:
            logger.info("Raw transcript written to %s", transcription.raw)
        for loop in transcription.loops:
            logger.info("Collapsed %s", loop)
        count = len(transcription.loops)
        logger.info(
            "%s %s collapsed; %s of %s lines kept",
            count,
            "loop" if count == 1 else "loops",
            transcription.kept,
            transcription.lines,
        )
        print(transcription.output)
        return
    if args.command == "init":
        try:
            logger.info(
                "Initializing new vault at %s", args.path.expanduser().resolve()
            )
            destination = init_vault(
                args.path, force=args.force, extensions=args.extension
            )
        except (OSError, ValueError) as exc:
            logger.error("Cannot create vault at %s: %s", args.path, exc)
            sys.exit(1)
        logger.info("New vault successfully initialized; validating")
        result = validate(destination)
    elif args.command == "extension":
        try:
            if args.extension_action == "update":
                destination = update_extension(
                    args.name, args.vault, allow_downgrade=args.allow_downgrade
                )
            else:
                change = (
                    enable_extension
                    if args.extension_action == "enable"
                    else remove_extension
                )
                destination = change(args.name, args.vault)
        except (OSError, ValueError) as exc:
            logger.error(
                "Cannot %s extension %s: %s", args.extension_action, args.name, exc
            )
            sys.exit(1)
        logger.info(
            "Extension %s %s; validating",
            args.name,
            {"enable": "enabled", "remove": "removed", "update": "updated"}[
                args.extension_action
            ],
        )
        result = validate(destination)
    elif args.command == "update":
        try:
            update = update_vault(
                args.vault,
                dry_run=args.dry_run,
                allow_downgrade=args.allow_downgrade,
                extensions=args.extensions,
            )
        except (OSError, ValueError) as exc:
            logger.error("Cannot update the vault: %s", exc)
            sys.exit(1)
        logger.info("Updating from Armarium %s to %s", update.previous, update.version)
        notes = {}
        for entry in update.changes:
            if entry.action not in DESCRIPTIONS:
                continue
            if entry.writes:
                notes[entry.path] = DESCRIPTIONS[entry.action]
            else:
                report = logger.warning if entry.action == "conflict" else logger.info
                report("%s: %s", entry.path, DESCRIPTIONS[entry.action])
        applied = not args.dry_run and not update.conflicts
        for name in update.extensions:
            logger.info(
                "Extension %s: %s with its current files",
                name,
                "replaced" if applied else "would be replaced",
            )
        report_changes(
            [
                *update.vault_files,
                *(f for files in update.extensions.values() for f in files),
            ],
            dry_run=not applied,
            notes=notes,
        )
        if args.dry_run:
            return
        if update.conflicts:
            count = len(update.conflicts)
            logger.error(
                "Nothing changed: %s %s. Resolve each in %s/, removing the "
                "marker lines, then run armarium update again",
                count,
                "file conflicts" if count == 1 else "files conflict",
                PENDING.as_posix(),
            )
            sys.exit(1)
        destination = update.root
        logger.info("Vault updated; validating")
        result = validate(destination)
    elif args.command == "add":
        try:
            options = {
                key: value
                for key, value in vars(args).items()
                if key not in {"command", "addition", "create"}
            }
            destination = args.create(**options)
        except (OSError, ValueError) as exc:
            logger.error("Cannot add %s: %s", args.addition, exc)
            sys.exit(1)
        logger.info("New %s successfully created; validating", args.addition)
        result = validate(find_vault(destination))
    elif args.command == "illustrate":
        try:
            illustration = ingest(
                args.record,
                args.picture,
                args.vault,
                style=args.style,
                directory=args.directory,
                output=args.output,
                max_bytes=args.max_bytes,
                max_edge=args.max_edge,
                opacity=args.opacity,
                overwrite=args.overwrite,
            )
        except (OSError, ValueError) as exc:
            logger.error("Cannot illustrate %s: %s", args.record, exc)
            sys.exit(1)
        if illustration.style is not None:
            logger.info("Used style %s", illustration.style)
        logger.info(
            "Wrote %s: %s px on its long edge, %s bytes",
            illustration.image,
            illustration.edge,
            illustration.size,
        )
        if illustration.replaced is not None:
            logger.info(
                "The record's image was %s, left in place", illustration.replaced
            )
        print(illustration.image)
        destination = illustration.record
        logger.info(
            "Set image in %s; validating",
            destination.relative_to(illustration.vault).as_posix(),
        )
        result = validate(destination, illustration.vault)
    else:
        result = validate(args.path, args.vault, jobs=args.jobs)
        result.report()
    if args.command in {"init", "add", "extension", "illustrate", "update"}:
        for diagnostic in result.diagnostics:
            if diagnostic.severity != "info":
                diagnostic.report()
    if result.failed:
        failed_files = result.failed_files
        noun = "file" if failed_files == 1 else "files"
        logger.error("%s %s failed validation", failed_files, noun)
        if args.command == "init":
            logger.error("Vault retained at %s for inspection", destination)
        elif args.command == "add":
            logger.error(
                "%s retained at %s for inspection",
                args.addition.capitalize(),
                destination,
            )
        elif args.command == "extension":
            logger.error("Extension change retained; see validation diagnostics above")
        elif args.command == "illustrate":
            logger.error("Image and record change retained for inspection")
        elif args.command == "update":
            logger.error("Update retained; see validation diagnostics above")
        sys.exit(1)
    if args.command in {"init", "add", "extension", "illustrate", "update"}:
        logger.info("Validation completed successfully")


if __name__ == "__main__":
    main()
