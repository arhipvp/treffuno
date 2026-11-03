import test from "node:test";
import assert from "node:assert/strict";
import { fragmentToken, localReturn } from "../src/lib/safe.ts";
test("redirect remains on a supported local route",()=>{
  assert.equal(localReturn("/en/account"),"/en/account");
  for(const x of ["https://evil.invalid","//evil.invalid","/de/\\evil","/de/x\nLocation: x"])
    assert.equal(localReturn(x),"/de/events");
});
test("token extraction rejects malformed and query-only secrets",()=>{
  assert.equal(fragmentToken("#token="+"a".repeat(43)),"a".repeat(43));
  assert.equal(fragmentToken("?token=short"),"");
  assert.equal(fragmentToken("#token=<script>"),"");
});
