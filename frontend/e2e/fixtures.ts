import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { join } from "node:path";
import { test as base } from "@playwright/test";

const root=fileURLToPath(new URL("../../",import.meta.url));
export const test=base.extend<{syntheticLimits:void}>({
  syntheticLimits:[async({baseURL},use)=>{
    if(new URL(baseURL??"").origin!=="http://localhost:18090")throw new Error("Browser fixtures require treffuno-test on localhost:18090");
    // Keep independent synthetic actors from sharing one NAT/IP quota. The real
    // limiter remains enabled inside each case and is covered by backend tests.
    execFileSync("docker",["compose","-p","treffuno-test","-f",join(root,"compose.yaml"),"exec","-T","backend","uv","run","--no-sync","python","manage.py","clear_test_limits"],{cwd:root,timeout:30000,stdio:"pipe"});
    await use();
  },{auto:true}],
});
