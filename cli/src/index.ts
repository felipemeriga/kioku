#!/usr/bin/env node
import { Command } from "commander";
import kleur from "kleur";
import { briefing } from "./commands/briefing.js";
import { doctor } from "./commands/doctor.js";
import { init } from "./commands/init.js";
import { login } from "./commands/login.js";
import { logout } from "./commands/logout.js";
import { graphIndex } from "./commands/graph-index.js";
import { ls } from "./commands/ls.js";
import { onPush } from "./commands/on-push.js";
import { openCmd } from "./commands/open.js";
import { quickstart } from "./commands/quickstart.js";
import { search } from "./commands/search.js";
import { history, evidence, codeSearch } from "./commands/recall.js";
import { sessionStart } from "./commands/session-start.js";
import { memoryCapture, memoryWorker, memorySync } from "./commands/memory.js";
import { evidenceCapture, evidenceWorker, evidenceSync, evidenceStatus, evidenceConfigure } from "./commands/evidence.js";
import { status } from "./commands/status.js";
import { whoami } from "./commands/whoami.js";
import { banner, printError, warn } from "./lib/banner.js";
import { readConfig } from "./lib/config.js";
import {
  availableUpdate,
  checkForUpdate,
  startUpdateChecks,
  isStandalone
} from "./lib/update-check.js";
import { VERSION } from "./lib/version.js";

// Verbose --version — intercept before commander shows the plain number.
if (process.argv.includes("-V") || process.argv.includes("--version")) {
  const cfgPath = process.env.XDG_CONFIG_HOME
    ? `${process.env.XDG_CONFIG_HOME}/kioku/config.json`
    : `${process.env.HOME}/.config/kioku/config.json`;
  console.log(`kioku  ${VERSION}`);
  console.log(`  node       ${process.version}`);
  console.log(`  platform   ${process.platform}-${process.arch}`);
  console.log(`  config     ${cfgPath}`);
  console.log(`  api base   ${readConfig().api_base}`);
  process.exit(0);
}

const program = new Command();

program
  .name("kioku")
  .description(
    "Wire a local repo to your kioku second-brain — MCP, SessionStart hook, CLAUDE.md."
  )
  .version(VERSION, "-V, --version", "Show version + runtime info")
  // Global flags — read early so every command respects them.
  .option("--quiet", "Suppress banner and progress lines")
  .option("--no-color", "Disable ANSI colors (same as NO_COLOR=1)")
  .option("--api-base <url>", "Override KIOKU_API_BASE for this invocation")
  .hook("preAction", (thisCommand) => {
    const opts = thisCommand.opts();
    if (opts.quiet) process.env.KIOKU_QUIET = "1";
    if (opts.color === false) process.env.NO_COLOR = "1";
    if (opts.apiBase) process.env.KIOKU_API_BASE = opts.apiBase;
  })
  .addHelpText(
    "after",
    `
Examples:
  $ kioku login                      # sign in via browser
  $ cd ~/repo && kioku init          # wire the current repo
  $ kioku ls                         # browse your workspace
  $ kioku briefing                   # view this repo's briefing
  $ kioku doctor                     # diagnose any issues

Environment:
  KIOKU_API_BASE   Backend REST URL (default: https://kioku.api.merigafy.com)
  KIOKU_MCP_URL    MCP SSE URL (default: derived from API base)
  KIOKU_DEBUG      Verbose logging for hooks and errors
  NO_COLOR               Disable ANSI colors
  KIOKU_QUIET      Suppress banner and progress lines

Docs: https://github.com/felipemeriga/kioku/tree/main/cli
`
  );

program
  .command("quickstart")
  .description("Sign in + wire the current repo in one guided flow")
  .option("--yes", "Skip prompts where a sensible default exists")
  .addHelpText(
    "after",
    `
Examples:
  $ cd ~/my-repo && kioku quickstart
  $ kioku quickstart --yes           # zero prompts, take all defaults
`
  )
  .action(async (opts) => {
    banner();
    try {
      await quickstart(opts);
    } catch (err) {
      printError(err);
      process.exitCode = 1;
    }
  });

program
  .command("login")
  .description("Sign in to Kioku")
  .option("--no-browser", "Print the URL instead of opening a browser")
  .addHelpText(
    "after",
    `
Examples:
  $ kioku login                      # open browser, wait for authorization
  $ kioku login --no-browser         # print URL instead (for headless envs)

If you need to resend the magic link, just run kioku login again.
`
  )
  .action(async (opts) => {
    banner();
    try {
      await login({ noBrowser: opts.browser === false });
    } catch (err) {
      printError(err);
      process.exitCode = 1;
    }
  });

program
  .command("init")
  .description("Wire the current repo — MCP, hooks, CLAUDE.md / AGENTS.md")
  .option("--root <name>", "Pre-select a root folder by name or id")
  .option("--yes", "Skip prompts where a sensible default exists")
  .option("--force", "Regenerate the briefing even if one already exists")
  .option(
    "--agent <claude|codex>",
    "Which coding agent to wire (default: auto-detect)"
  )
  .option("--codex", "Shorthand for --agent codex")
  .addHelpText(
    "after",
    `
Examples:
  $ kioku init                              # interactive with smart defaults
  $ kioku init --yes                        # no prompts, take all defaults
  $ kioku init --root my-company            # pre-select root
  $ kioku init --force                      # regenerate an existing briefing
  $ kioku init --agent codex                # wire OpenAI Codex instead of Claude
`
  )
  .action(async (opts) => {
    banner();
    try {
      const { isInteractive } = await import("./ui/theme.js");
      if (isStandalone() && isInteractive() && !opts.yes) {
        const latest = await availableUpdate(VERSION);
        if (latest) {
          const { confirm } = await import("@inquirer/prompts");
          const accepted = await confirm({
            message: `Kioku ${latest} is available (installed: ${VERSION}). Update now?`,
            default: true
          });
          if (accepted) {
            try {
              const { installNativeUpdate } =
                await import("./lib/native-update.js");
              await installNativeUpdate(latest);
              process.env.KIOKU_NO_UPDATE_CHECK = "1";
              console.log(
                process.platform === "win32"
                  ? "Update will finish after Kioku exits. Run kioku init again shortly."
                  : "Update complete. Run kioku init again with the new version."
              );
              return;
            } catch (error) {
              warn(
                `Update failed: ${error instanceof Error ? error.message : String(error)}`
              );
              warn("Continuing init with the installed version.");
            }
          }
        }
      }
      await init(process.cwd(), opts);
    } catch (err) {
      printError(err);
      process.exitCode = 1;
    }
  });

program
  .command("internal-manabi-run <config>", { hidden: true })
  .description("Internal supervised Manabi process")
  .action(async (config: string) => {
    const { runManabiDaemon } = await import("./lib/manabi-client.js");
    await runManabiDaemon(config);
  });

program
  .command("internal-manabi-pause", { hidden: true })
  .description("Pause a previously installed Manabi service")
  .action(async () => {
    try {
      const { pauseInstalledManabi } = await import("./lib/manabi.js");
      pauseInstalledManabi();
    } catch (error) {
      printError(error);
      process.exitCode = 1;
    }
  });

program
  .command("session-start")
  .description("Fetch a compact briefing (used by the SessionStart hook)")
  .action(async () => {
    try {
      await sessionStart();
    } catch (err) {
      // never fail a hook — just be quiet
      if (process.env.KIOKU_DEBUG) console.error(err);
    }
  });

program.command("memory-capture", { hidden: true })
  .requiredOption("--agent <claude_code|codex>")
  .action(async ({ agent }) => {
    if (agent === "claude_code" || agent === "codex")
      await memoryCapture(agent);
    if (agent === "codex") console.log("{}");
  });

program.command("memory-worker", { hidden: true })
  .requiredOption("--agent <claude_code|codex>")
  .action(async ({ agent }) => {
    if (agent !== "claude_code" && agent !== "codex") return;
    try { await memoryWorker(agent); }
    catch (err) { if (process.env.KIOKU_DEBUG) console.error(err); }
  });

program.command("memory-sync")
  .description("Retry upload of local agent memory journals")
  .action(async () => {
    try { await memorySync(); }
    catch (err) { printError(err); process.exitCode = 1; }
  });

program.command("evidence-capture", { hidden: true })
  .requiredOption("--agent <claude_code|codex>")
  .action(async ({ agent }) => {
    try { if (agent === "claude_code" || agent === "codex") await evidenceCapture(agent); }
    catch { /* durable intent/recovery is independent of the foreground agent */ }
    console.log("{}");
  });
program.command("evidence-worker", { hidden: true })
  .requiredOption("--root <path>")
  .action(async ({ root }) => { try { await evidenceWorker(root); } catch { /* next hook retries durable jobs */ } });
program.command("evidence-sync")
  .description("Retry original-evidence capture and upload for this repository")
  .action(async () => { try { await evidenceSync(); } catch (err) { printError(err); process.exitCode = 1; } });
program.command("evidence-status")
  .description("Show local originals, upload backlog and capture gaps")
  .option("--enable", "Enable original-evidence capture in this repository")
  .option("--disable", "Pause original-evidence capture; journals are unchanged")
  .action(({ enable, disable }) => {
    try {
      if (enable && disable) throw new Error("Choose --enable or --disable");
      if (enable || disable) evidenceConfigure(Boolean(enable));
      console.log(JSON.stringify(evidenceStatus(process.cwd()), null, 2));
    } catch (err) { printError(err); process.exitCode = 1; }
  });

program
  .command("index")
  .description("Extract and upload this repo's code graph for agent navigation")
  .action(async () => {
    try {
      await graphIndex();
    } catch (err) {
      if (process.env.KIOKU_DEBUG) console.error(err);
      process.exitCode = 1;
    }
  });

program
  .command("on-push")
  .description(
    "Refresh 'activity' after a git push (used by the PostToolUse hook)"
  )
  .action(async () => {
    try {
      await onPush();
    } catch (err) {
      // never fail a hook
      if (process.env.KIOKU_DEBUG) console.error(err);
    }
  });

program
  .command("doctor")
  .description("Run health checks — backend, MCP, session, per-repo files")
  .action(async () => {
    banner();
    try {
      await doctor();
    } catch (err) {
      printError(err);
      process.exitCode = 1;
    }
  });

program
  .command("logout")
  .description("Sign out — clears local tokens")
  .action(async () => {
    banner();
    try {
      await logout();
    } catch (err) {
      printError(err);
      process.exitCode = 1;
    }
  });

program
  .command("ls [path]")
  .description(
    "Browse your workspace — list roots, or list a folder's children"
  )
  .option("--json", "Machine-readable JSON output")
  .addHelpText(
    "after",
    `
Examples:
  $ kioku ls                # list root folders
  $ kioku ls personal       # list children of the 'personal' root
  $ kioku ls cosm/c360-lead # deep path
  $ kioku ls --json         # JSON for scripting
`
  )
  .action(async (path, opts) => {
    if (!opts.json) banner();
    try {
      await ls(path, opts);
    } catch (err) {
      printError(err);
      process.exitCode = 1;
    }
  });

program
  .command("briefing")
  .description(
    "View this repo's briefing — the same content Claude sees at session start"
  )
  .option("--section <name>", "Show only one section")
  .option("--json", "Machine-readable JSON output")
  .addHelpText(
    "after",
    `
Examples:
  $ kioku briefing                          # current five-section briefing
  $ kioku briefing --section deployment     # just one section
  $ kioku briefing --json | jq .sections.overview
`
  )
  .action(async (opts) => {
    if (!opts.json) banner();
    try {
      await briefing(opts);
    } catch (err) {
      printError(err);
      process.exitCode = 1;
    }
  });

program
  .command("whoami")
  .description("Print the signed-in email + user id")
  .option("--json", "Machine-readable JSON output")
  .action(async (opts) => {
    try {
      await whoami(opts);
    } catch (err) {
      printError(err);
      process.exitCode = 1;
    }
  });

program
  .command("open [target]")
  .description("Open the web UI in a browser — this repo's folder if wired")
  .option("--json", "Print the URL instead of opening")
  .addHelpText(
    "after",
    `
Examples:
  $ kioku open                    # opens the current repo's folder
  $ kioku open personal           # opens the 'personal' root by id/name
  $ kioku open --json | jq -r .url
`
  )
  .action(async (target, opts) => {
    if (!opts.json) banner();
    try {
      await openCmd(target, opts);
    } catch (err) {
      printError(err);
      process.exitCode = 1;
    }
  });

// JSON preserves evidence references, coverage warnings and pagination without truncation.
program.command("history [query...]")
  .description("Search agent originals or browse activity (JSON, same scoped MCP tool)")
  .option("--folder <name>", "Narrow to a folder name, path or UUID")
  .option("--from <date>", "First local day, YYYY-MM-DD")
  .option("--through <date>", "Last local day, inclusive")
  .option("--as-of <cutoff>", "Historical cutoff: local date or timestamp with offset")
  .option("--timezone <iana>", "IANA timezone (default: this computer's timezone)")
  .option("--session <id>", "Narrow to an agent session")
  .option("--strategy <mode>", "original, journal-guided, or semantic (related earlier work)")
  .option("--evidence-mode <mode>", "hydrate or cached-preview")
  .option("--order <order>", "chronological, latest or relevance", "chronological")
  .option("--limit <n>", "Results per page", "10")
  .option("--offset <n>", "Pagination offset", "0")
  .option("--json", "JSON output (default)")
  .action(async (query, opts) => {
    try { await history(query.join(" "), opts); }
    catch (err) { printError(err); process.exitCode = 1; }
  });

program.command("evidence <reference>")
  .description("Read original evidence from a history reference, retaining its cutoff (JSON)")
  .option("--before <n>", "Neighboring records before the match", "1")
  .option("--after <n>", "Neighboring records after the match", "1")
  .option("--chars <n>", "Maximum returned characters", "8000")
  .option("--json", "JSON output (default)")
  .action(async (reference, opts) => {
    try { await evidence(reference, opts); }
    catch (err) { printError(err); process.exitCode = 1; }
  });

program.command("code-search <query...>")
  .description("Search indexed code by behavior using the MCP code_search tool (JSON)")
  .option("--folder <name>", "Narrow to a repository or folder")
  .option("--language <language>", "Filter language, e.g. rust or python")
  .option("--limit <n>", "Maximum results", "8")
  .option("--json", "JSON output (default)")
  .action(async (query, opts) => {
    try { await codeSearch(query.join(" "), opts); }
    catch (err) { printError(err); process.exitCode = 1; }
  });

program
  .command("search <query...>")
  .description(
    "Search documents and indexed code — same tool coding agents use"
  )
  .option("--json", "Machine-readable JSON output")
  .option("--limit <n>", "How many hits to return (1-25, default 5)")
  .option("--folder <name>", "Narrow to a specific folder inside your scope")
  .addHelpText(
    "after",
    `
Examples:
  $ kioku search how does deploy work
  $ kioku search --limit 10 retrieval filter grammar
  $ kioku search --json 'ruff format' | jq '.hits[0]'
`
  )
  .action(async (queryParts, opts) => {
    if (!opts.json) banner();
    try {
      await search(queryParts.join(" "), opts);
    } catch (err) {
      printError(err);
      process.exitCode = 1;
    }
  });

program
  .command("status")
  .description("Show login + repo binding status")
  .action(async () => {
    try {
      await status();
    } catch (err) {
      printError(err);
      process.exitCode = 1;
    }
  });

// No subcommand + interactive TTY → launch the home menu. Non-TTY (pipes,
// CI, hooks) falls through to help so scripts never block.
if (process.argv.length <= 2) {
  const { isInteractive } = await import("./ui/theme.js");
  if (isInteractive()) {
    (async () => {
      const { runHome } = await import("./commands/home.js");
      const stopUpdates = startUpdateChecks(VERSION);
      try {
        await runHome();
      } finally {
        stopUpdates();
      }
      process.exit(0);
    })();
  } else {
    program.outputHelp();
    process.exit(0);
  }
} else {
  program.parseAsync(process.argv).then(() => {
    // Fire-and-forget update check AFTER the main command finishes so
    // we don't add latency to hot-path commands.
    if (!process.argv.includes("internal-manabi-run"))
      void checkForUpdate(VERSION);
  });
}
