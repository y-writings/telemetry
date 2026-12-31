// From the repository root, install test dependencies in a temporary directory:
// dir=$(mktemp -d)
// npm install --prefix "$dir" --ignore-scripts @actions/expressions@0.3.62 yaml@2.9.1
// cp tests/comment-approve.test.mjs "$dir/" && node --test "$dir/comment-approve.test.mjs"
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { Evaluator, Lexer, Parser, data } from "@actions/expressions";
import { parse } from "yaml";

const workflow = parse(readFileSync(".github/workflows/00-comment-approve.yaml", "utf8"));
const { tokens } = new Lexer(workflow.jobs.approve.if).lex();
const condition = new Parser(tokens, ["github"], []).parse();

const comment = {
  event_name: "issue_comment",
  event: {
    action: "created",
    issue: { state: "open", pull_request: {} },
    comment: { body: "approve", user: { id: 96107941, login: "renamed-owner" } },
  },
};

function allows(github) {
  const context = JSON.parse(JSON.stringify({ github }), data.reviver);
  return new Evaluator(condition, context).evaluate().coerceString() === "true";
}

test("the same account can approve after a rename", () => {
  assert.equal(allows(comment), true);
});

for (const [reason, change] of Object.entries({
  "old login under another ID": g => { g.event.comment.user = { id: 42, login: "y-writings" }; },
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
