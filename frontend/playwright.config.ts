import { defineConfig, devices } from "@playwright/test";
export default defineConfig({
  testDir: "./e2e", fullyParallel: false, workers: 1, retries: 0, timeout: 60000,
  expect: { timeout: 12000 }, reporter: [["list"]],
  use: { baseURL: process.env.BASE_URL ?? "http://localhost:18090", trace: "retain-on-failure",
    screenshot: "only-on-failure", channel: process.env.PLAYWRIGHT_CHANNEL },
  projects: [
    { name: "desktop", use: { ...devices["Desktop Chrome"], viewport: {width:1440,height:1000} } },
    { name: "mobile", use: { ...devices["Desktop Chrome"], viewport: {width:390,height:844}, isMobile:true, hasTouch:true } },
  ],
});
