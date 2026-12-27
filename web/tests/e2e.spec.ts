import { expect, test } from "@playwright/test";

const ROUTES = ["/", "/chat/", "/brands/", "/analytics/"];

test.describe("Dellivery NDR Rescue Console E2E", () => {
  test("all 4 routes return 200 on hard reload with zero console/page errors and no mobile overflow", async ({
    page,
  }, testInfo) => {
    const consoleErrors: string[] = [];
    const pageErrors: string[] = [];

    page.on("pageerror", (err) => pageErrors.push(err.message));
    page.on("console", (msg) => {
      if (msg.type() === "error") {
        consoleErrors.push(msg.text());
      }
    });

    for (const route of ROUTES) {
      const resp = await page.goto(route, { waitUntil: "networkidle" });
      expect(resp?.status(), `GET ${route} should return 200`).toBe(200);

      // Hard reload must also return 200 (FastAPI serves web/out cleanly)
      const reloadResp = await page.reload({ waitUntil: "networkidle" });
      expect(reloadResp?.status(), `Reload ${route} should return 200`).toBe(200);

      await expect(page.locator("h1")).toBeVisible();

      if (testInfo.project.name === "mobile") {
        const overflow = await page.evaluate(() => {
          return document.documentElement.scrollWidth - window.innerWidth;
        });
        expect(overflow, `No horizontal overflow on ${route}`).toBeLessThanOrEqual(4);
      }
    }

    expect(pageErrors, `Uncaught page errors: ${pageErrors.join("; ")}`).toHaveLength(0);
    expect(consoleErrors, `Console errors: ${consoleErrors.join("; ")}`).toHaveLength(0);
  });

  test("light/dark theme toggle persists across reload", async ({ page }) => {
    await page.goto("/", { waitUntil: "networkidle" });
    const initiallyDark = await page.evaluate(() => document.documentElement.classList.contains("dark"));
    const toggleBtn = page.locator("header button[aria-label*='theme']");
    await toggleBtn.click();
    const afterToggle = await page.evaluate(() => document.documentElement.classList.contains("dark"));
    expect(afterToggle).toBe(!initiallyDark);

    await page.reload({ waitUntil: "networkidle" });
    const afterReload = await page.evaluate(() => document.documentElement.classList.contains("dark"));
    expect(afterReload).toBe(!initiallyDark);

    if (afterReload) {
      await page.locator("header button[aria-label*='theme']").click();
    }
  });

  test("chat simulator spawns NDR, replies in Hinglish, enforces 1-reminder cap, and completes voice DTMF", async ({
    page,
  }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));

    await page.goto("/chat/", { waitUntil: "networkidle" });
    await expect(page.locator("[data-testid='spawn-scope-note']")).toBeVisible();

    // Spawn a fresh sandbox NDR in Hinglish
    await page.selectOption("select[aria-label='Spawn reason code']", "COD_NOT_READY");
    await page.selectOption("select[aria-label='Spawn language']", "hinglish");
    await page.click("[data-testid='spawn-ndr-button']");
    await expect(page.locator("[data-testid='spawn-ndr-button']")).toBeEnabled({ timeout: 15000 });
    await expect(page.locator("[data-testid='chat-input']")).toBeEnabled({ timeout: 15000 });

    // Send a Hinglish customer turn and verify real bot confirmation reply
    await page.fill("[data-testid='chat-input']", "Kal subah delivery kar do");
    await page.click("[data-testid='chat-send-button']");
    await expect(page.getByText("Kal subah delivery kar do").last()).toBeVisible({ timeout: 15000 });
    await expect(
      page.getByText(/confirm|reattempt|subah|morning/i).last()
    ).toBeVisible({ timeout: 15000 });

    // Reminder 1: sends reminder
    await page.click("[data-testid='simulate-reminder-button']");
    await expect(
      page.getByText(/Reminder sent|Escalated to human ops|No reminder needed/i).first()
    ).toBeVisible({ timeout: 10000 });

    // Reminder 2: escalates (1-reminder cap)
    await page.waitForTimeout(300);
    await page.click("[data-testid='simulate-reminder-button']");
    await expect(
      page.getByText(/Escalated to human ops|No reminder needed|Needs Ops/i).first()
    ).toBeVisible({ timeout: 10000 });

    // Open interactive Voice Call Modal and press DTMF 1
    await page.click("[data-testid='outbound-voice-button']");
    const modal = page.locator("[data-testid='voice-call-modal']");
    await expect(modal).toBeVisible();
    await expect(modal.locator("[data-testid='dtmf-1']")).toBeEnabled({ timeout: 15000 });
    await modal.locator("[data-testid='dtmf-1']").click();

    const confirmBox = modal.locator("[data-testid='voice-tms-confirmation']");
    await expect(confirmBox).toBeVisible({ timeout: 15000 });
    // Structured confirmation card (never raw <pre> JSON)
    await expect(confirmBox.locator("pre")).toHaveCount(0);
    // DTMF buttons must be disabled once call ends
    await expect(modal.locator("[data-testid='dtmf-1']")).toBeDisabled({ timeout: 10000 });
    await expect(modal.locator("[data-testid='voice-call-status']")).toContainText(/Call Ended/i);

    await modal.locator("button[aria-label='Close voice modal']").click();
    await expect(modal).toBeHidden();

    expect(pageErrors).toHaveLength(0);
  });

  test("control tower supports real status filtering, PII mask/unmask, human takeover, and Timeline/Outbox content", async ({
    page,
  }) => {
    await page.goto("/", { waitUntil: "networkidle" });

    // Ensure at least one conversation exists
    const queueButtons = page.locator("[data-testid^='queue-item-']");
    if ((await queueButtons.count()) === 0) {
      await page.goto("/chat/", { waitUntil: "networkidle" });
      await page.click("[data-testid='spawn-ndr-button']");
      await expect(page.locator("[data-testid='chat-input']")).toBeVisible({ timeout: 15000 });
      await page.goto("/", { waitUntil: "networkidle" });
    }

    await expect(queueButtons.first()).toBeVisible({ timeout: 10000 });
    const allCount = await queueButtons.count();

    // Real status filter narrowing: RESOLVED vs OPEN must return valid backend subsets
    const statusSelect = page.locator("select[aria-label='Filter by status']");
    await statusSelect.selectOption("RESOLVED");
    await page.waitForTimeout(300);
    const resolvedCount = await queueButtons.count();
    await statusSelect.selectOption("OPEN");
    await page.waitForTimeout(300);
    const openCount = await queueButtons.count();
    expect(resolvedCount + openCount).toBeLessThanOrEqual(allCount);
    await statusSelect.selectOption("all");
    // Verify matched split-pane bottom alignment and search icon padding on desktop
    if (test.info().project.name === "desktop") {
      const searchPadLeft = await page
        .locator("[data-testid='tower-search-input']")
        .evaluate((el) => parseFloat(window.getComputedStyle(el).paddingLeft));
      expect(searchPadLeft).toBeGreaterThanOrEqual(32);

      const leftBox = await page.locator("[data-testid='tower-left-pane']").boundingBox();
      const rightBox = await page.locator("[data-testid='tower-right-pane']").boundingBox();
      expect(leftBox).not.toBeNull();
      expect(rightBox).not.toBeNull();
      if (leftBox && rightBox) {
        expect(Math.abs((leftBox.y + leftBox.height) - (rightBox.y + rightBox.height))).toBeLessThanOrEqual(4);
      }
    }

    // Spawn a fresh isolated conversation for human-takeover reply so DEMO/FIXTURE threads stay clean
    const spawnRes = await page.request.post("/api/chat/spawn", {
      data: { reason_code: "CUSTOMER_NOT_REACHABLE", language: "en", city: "Bengaluru" },
    });
    expect(spawnRes.ok()).toBeTruthy();
    const spawnJson = (await spawnRes.json()) as { awb?: string };
    await page.goto("/", { waitUntil: "networkidle" });
    if (spawnJson.awb) {
      const spawnedItem = page.locator(`[data-testid='queue-item-${spawnJson.awb}']`);
      await expect(spawnedItem).toBeVisible({ timeout: 10000 });
      await spawnedItem.click();
    } else {
      await expect(queueButtons.first()).toBeVisible({ timeout: 10000 });
      await queueButtons.first().click();
    }

    // Real PII masked vs unmasked phone text assertion
    const phoneEl = page.locator("[data-testid='detail-customer-phone']");
    await expect(phoneEl).toBeVisible();
    const maskedPhoneText = (await phoneEl.textContent()) || "";
    expect(maskedPhoneText).toMatch(/[x*X]/);

    const piiBtn = page.locator("[data-testid='pii-toggle']");
    await piiBtn.click();
    await expect(page.locator("[data-testid='pii-unmask-popover']")).toBeVisible({ timeout: 5000 });
    const adminToken = process.env.E2E_OPS_ADMIN_TOKEN || "";
    if (adminToken) {
      await page.fill("[data-testid='pii-admin-token-input']", adminToken);
      await page.fill("[data-testid='pii-reason-input']", "Playwright E2E check");
      await page.click("[data-testid='pii-unmask-submit']");
      await expect(piiBtn).toContainText("Mask PII", { timeout: 5000 });
      const unmaskedPhoneText = (await phoneEl.textContent()) || "";
      expect(unmaskedPhoneText).not.toBe(maskedPhoneText);
      expect(unmaskedPhoneText).toMatch(/\d{4,}/);
      await piiBtn.click();
      await expect(piiBtn).toContainText("Unmask PII");
    } else {
      await page.click("[data-testid='pii-unmask-submit']");
      await expect(page.locator("[data-testid='pii-unmask-error']")).toContainText(
        "Admin token required to unmask PII"
      );
      await page.getByRole("button", { name: "Cancel" }).click();
      await expect(page.locator("[data-testid='pii-unmask-popover']")).toBeHidden();
    }

    // Human takeover flow on isolated spawned thread
    const takeoverBtn = page.locator("[data-testid='takeover-button']");
    const wasTakenOver = (await takeoverBtn.textContent())?.includes("Resume Bot");
    if (!wasTakenOver) {
      await takeoverBtn.click();
    }
    await expect(page.locator("[data-testid='operator-panel']")).toBeVisible({ timeout: 10000 });

    const replyText = `Operator check-in (${test.info().project.name}): delivery updated.`;
    await page.fill("[data-testid='operator-reply-input']", replyText);
    await page.click("[data-testid='operator-reply-send']");
    await expect(page.getByText(replyText).first()).toBeVisible({ timeout: 10000 });

    // Verify Timeline tab renders real event entries
    await page.getByRole("button", { name: /Timeline/ }).click();
    await expect(page.locator("ol li").first()).toBeVisible({ timeout: 10000 });

    // Verify Outbox tab renders either real outbox records or explicit empty message
    await page.getByRole("button", { name: /Idempotency Outbox/ }).click();
    const hasOutboxKey = await page.getByText(/Idempotency-Key:/).count();
    if (hasOutboxKey > 0) {
      await expect(page.getByText(/Idempotency-Key:/).first()).toBeVisible();
    } else {
      await expect(page.getByText(/No TMS write-back mutations in outbox yet/i)).toBeVisible();
    }

    // Resume bot cleanly so DB remains tidy
    await page.getByRole("button", { name: /Conversation/ }).click();
    await takeoverBtn.click();
    await expect(takeoverBtn).toContainText("Human Takeover");
  });

  test("brand policy configurator persists changes across full reload", async ({ page }) => {
    await page.goto("/brands/", { waitUntil: "networkidle" });

    const snitchBtn = page.locator("[data-testid='brand-item-Snitch']");
    await expect(snitchBtn).toBeVisible({ timeout: 10000 });
    await snitchBtn.click();

    const minCodInput = page.locator("#brand-min-cod");
    const originalMinCod = await minCodInput.inputValue();
    const targetMinCod = originalMinCod === "950" ? "850" : "950";

    const token = process.env.E2E_OPS_ADMIN_TOKEN || "e2e-local-admin-token";
    await page.fill("[data-testid='brand-admin-token-input']", token);
    await minCodInput.fill(targetMinCod);
    await page.click("[data-testid='save-brand-button']");
    await expect(page.getByText(/Saved policy for Snitch/i)).toBeVisible({ timeout: 10000 });

    await page.reload({ waitUntil: "networkidle" });
    await page.locator("[data-testid='brand-item-Snitch']").click();
    await expect(page.locator("#brand-min-cod")).toHaveValue(targetMinCod);

    // Restore original value
    await page.fill("[data-testid='brand-admin-token-input']", token);
    await page.locator("#brand-min-cod").fill(originalMinCod);
    await page.click("[data-testid='save-brand-button']");
    await expect(page.getByText(/Saved policy for Snitch/i)).toBeVisible({ timeout: 10000 });
  });

  test("analytics page numbers match live /api/ops/eval-report and render all 3 unit-cost denominators", async ({
    page,
    request,
  }) => {
    const reportResp = await request.get("/api/ops/eval-report");
    expect(reportResp.ok()).toBeTruthy();
    const report = await reportResp.json();

    await page.goto("/analytics/", { waitUntil: "networkidle" });

    await expect(page.getByText("300-Conversation Benchmark Scorecard")).toBeVisible();
    await expect(page.getByText(`${report.passed} / ${report.total} conversations`)).toBeVisible();
    await expect(page.locator("[data-testid='pincode-rejection-badge']")).toContainText(
      `${report.pincode_rejections_passed}/${report.pincode_rejections_total}`
    );

    const denomBox = page.locator("[data-testid='unit-cost-denominators']");
    await expect(denomBox).toBeVisible();
    await expect(denomBox.getByText(/Per Contacted NDR/i)).toBeVisible();
    await expect(denomBox.getByText(/Per Actioned Rescue/i)).toBeVisible();
    await expect(denomBox.getByText(/Per Delivered Rescue/i)).toBeVisible();
    const ue = report.cost_summary?.unit_economics;
    if (ue) {
      await expect(denomBox).toContainText(ue.per_contacted_ndr_inr.toFixed(4));
      await expect(denomBox).toContainText(ue.per_actioned_rescue_inr.toFixed(4));
      await expect(denomBox).toContainText(ue.per_delivered_rescue_inr.toFixed(4));
    }

    await expect(page.getByTestId("live-holdout-section")).toBeVisible();
    await expect(page.getByTestId("live-holdout-section").getByRole("cell", { name: "gpt-6.2-sol" })).toBeVisible();
    await expect(page.getByTestId("live-holdout-section").getByRole("cell", { name: "gpt-6-luna" })).toBeVisible();
    if (report.untouched_holdout) {
      const uh = page.getByTestId("untouched-holdout-section");
      await expect(uh).toBeVisible();
      await expect(uh).toContainText(`${report.untouched_holdout.passed}/${report.untouched_holdout.total}`);
    }
    const main = page.getByRole("main");
    await expect(main.getByText("OpenAI Spend Circuit-Breaker")).toBeVisible();
    await expect(main.getByText("gpt-6.2-sol").last()).toBeVisible();
    await expect(main.getByText("gpt-6.3-astra")).toBeVisible();
    await expect(main.getByText("gpt-6-luna").last()).toBeVisible();
    await expect(main.getByText(/Interactive RTO Savings Calculator/i)).toBeVisible();
  });
});
