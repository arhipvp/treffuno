import { test } from "node:test";
import assert from "node:assert/strict";
import { inline, safeLink } from "../src/lib/rich-text.ts";
import { UpdateFilter } from "../src/lib/update-filter.ts";

test("limited text accepts formatting and safe links",()=>{
  assert.deepEqual(inline("**Shared** *plan* [Details](https://example.invalid/path)" ).map(part=>part.kind),["strong","text","em","text","link"]);
  assert.equal(safeLink("https://example.invalid/a"),"https://example.invalid/a");
  assert.equal(safeLink("mailto:friend@example.invalid"),"mailto:friend@example.invalid");
});
test("dangerous schemes, credentials and control characters never become links",()=>{
  for(const value of ["javascript:alert(1)","data:text/html,test","http://example.invalid","https://user:pass@example.invalid","mailto:test@example.invalid%0aBcc:other@example.invalid"] )assert.equal(safeLink(value),null);
  assert.ok(inline("[click](javascript:alert(1)) <script>alert(1)</script>").every(part=>part.kind==="text"));
  assert.equal(inline("*".repeat(10000)).length,1);
});
test("updates deduplicate and compare revisions per resource",()=>{
  const filter=new UpdateFilter();
  assert.equal(filter.accept("key-a","task:one",3),true);
  assert.equal(filter.accept("key-a","task:one",3),false);
  assert.equal(filter.accept("key-b","task:one",2),false);
  assert.equal(filter.accept("key-c","task:two",1),true);
  assert.equal(filter.accept("key-d","task:one",4),true);
});
