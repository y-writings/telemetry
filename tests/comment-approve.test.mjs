// From the repository root, install test dependencies in a temporary directory:
// dir=$(mktemp -d)
// npm install --prefix "$dir" --ignore-scripts @actions/expressions@0.3.62 yaml@2.9.1
// cp tests/comment-approve.test.mjs "$dir/" && node --test "$dir/comment-approve.test.mjs"
import { spawnSync } from "node:child_process";
import assert from "node:assert/strict";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import test from "node:test";
import { Evaluator, Lexer, Parser, data } from "@actions/expressions";
import { parse } from "yaml";

const workflow = parse(readFileSync(".github/workflows/00-comment-approve.yaml", "utf8"));
const entire = parse(readFileSync(".github/workflows/00-entire-checkpoint-collection.yaml", "utf8"));

const comment = {
  event_name: "issue_comment",
  event: {
    action: "created",
    repository: { owner: { id: 96107941 } },
    issue: { state: "open", pull_request: {} },
    comment: { body: "approve", user: { type: "User", id: 96107941, login: "renamed-owner" } },
  },
};

function matches(expression, github, vars = {}) {
  const { tokens } = new Lexer(expression).lex();
  const condition = new Parser(tokens, ["github", "vars"], []).parse();
  const context = JSON.parse(JSON.stringify({ github, vars }), data.reviver);
  return new Evaluator(condition, context).evaluate().coerceString() === "true";
}

function allows(github) {
  const { approve } = workflow.jobs;
  if (!matches(approve.if, github)) return false;
  const [check, token, approval] = approve.steps;
  for (const step of [token, approval]) {
    assert.equal(step.if, "steps.check.outputs.matched == 'true'");
  }
  const directory = mkdtempSync(join(tmpdir(), "approve-"));
  const output = join(directory, "output");
  try {
    writeFileSync(output, "");
    const result = spawnSync("bash", ["-ec", check.run], {
      input: JSON.stringify(github.event),
      env: {
        PATH: process.env.PATH,
        GITHUB_EVENT_NAME: github.event_name,
        GITHUB_EVENT_PATH: "-",
        GITHUB_OUTPUT: output,
      },
      encoding: "utf8",
    });
    assert.equal(result.status, 0, result.stderr);
    return readFileSync(output, "utf8").trim() === "matched=true";
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
}

test("the same account can approve after a rename", () => {
  assert.equal(allows(comment), true);
});

for (const [reason, change] of Object.entries({
  "old login under another ID": g => { g.event.comment.user = { type: "User", id: 42, login: "y-writings" }; },
  "string ID": g => { g.event.comment.user.id = "96107941"; },
  "different repository owner": g => { g.event.repository.owner.id = 42; },
  "bot": g => { g.event.comment.user.type = "Bot"; },
  "uppercase command": g => { g.event.comment.body = "APPROVE"; },
  "missing ID": g => { delete g.event.comment.user.id; },
  "other event": g => { g.event_name = "pull_request_target"; },
  "edited comment": g => { g.event.action = "edited"; },
  "ordinary issue": g => { delete g.event.issue.pull_request; },
  "closed PR": g => { g.event.issue.state = "closed"; },
  "other command": g => { g.event.comment.body = "approve later"; },
})) {
  test("rejects " + reason, () => {
    const github = structuredClone(comment);
    change(github);
    assert.equal(allows(github), false);
  });
}

test("only same-repository PRs may use the app or update checkpoints", () => {
  for (const [file, job] of [[workflow, "approve-docs-and-config"], [entire, "update-pr-body"]]) {
    assert.ok(file.on.pull_request);
    assert.equal(file.on.pull_request_target, undefined);
    const github = {
      event_name: "pull_request", repository: "owner/repo",
      event: { pull_request: { head: { repo: { full_name: "owner/repo" } } } },
    };
    const configured = { PR_APPROVER_APP_ID: "123" };
    assert.equal(matches(file.jobs[job].if, github, configured), true);
    if (file === workflow) {
      // Both token issuance and approval are inside this job.
      assert.equal(matches(file.jobs[job].if, github), false);
      assert.equal(matches(file.jobs[job].if, github, { PR_APPROVER_APP_ID: "" }), false);
    } else {
      assert.equal(matches(file.jobs[job].if, github), true);
    }
    github.event.pull_request.head.repo.full_name = "fork/repo";
    assert.equal(matches(file.jobs[job].if, github, configured), false);
  }
});
