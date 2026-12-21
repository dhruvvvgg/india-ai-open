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
        const text = msg.text();
        // Only ignore harmless external network favicon/font errors if any
        if (!text.includes("favicon.ico")) {
          consoleErrors.push(text);
        }
      }
    });

    for (const route of ROUTES) {
      const resp = await page.goto(route, { waitUntil: "networkidle" });
      expect(resp?.status(), `GET ${route} should return 200`).toBe(200);

      // Hard reload must also return 200 (FastAPI serves web/out cleanly)
      const reloadResp = await page.reload({ waitUntil: "networkidle" });
      expect(reloadResp?.status(), `Reload ${route} should return 200`).toBe(200);

      await expect(page.locator("h1")).toBeVisible();

      // Check horizontal overflow on mobile viewport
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

    // Restore light theme
    if (afterReload) {
      await page.locator("header button[aria-label*='theme']").click();
    }
  });

  test("chat simulator spawns NDR, handles reply, reminder, and outbound voice call modal", async ({
    page,
  }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));

    await page.goto("/chat/", { waitUntil: "networkidle" });

    // Spawn a fresh sandbox NDR (works against live TMS or tagged local demo fallback)
    await page.selectOption("select[aria-label='Spawn reason code']", "COD_NOT_READY");
    await page.selectOption("select[aria-label='Spawn language']", "hinglish");
    await page.click("[data-testid='spawn-ndr-button']");

    // Wait for composer to become active
    await expect(page.locator("[data-testid='chat-input']")).toBeVisible({ timeout: 15000 });

    // Send a Hinglish customer turn
    await page.fill("[data-testid='chat-input']", "Kal subah delivery kar do");
    await page.click("[data-testid='chat-send-button']");
    await expect(page.getByText("Kal subah delivery kar do")).toBeVisible({ timeout: 15000 });

    // Simulate reminder
    await page.click("[data-testid='simulate-reminder-button']");
    await page.waitForTimeout(500);

    // Open interactive Voice Call Modal and press DTMF 1
    await page.click("[data-testid='outbound-voice-button']");
    const modal = page.locator("[data-testid='voice-call-modal']");
    await expect(modal).toBeVisible();
    await expect(modal.locator("[data-testid='dtmf-1']")).toBeEnabled({ timeout: 15000 });
    await modal.locator("[data-testid='dtmf-1']").click();

    await expect(modal.locator("[data-testid='voice-tms-confirmation']")).toBeVisible({ timeout: 15000 });
    await modal.locator("button[aria-label='Close voice modal']").click();
    await expect(modal).toBeHidden();

    expect(pageErrors).toHaveLength(0);
  });

  test("control tower supports filtering, PII toggle, human takeover, operator reply, and tabs", async ({
    page,
  }) => {
    await page.goto("/", { waitUntil: "networkidle" });

    // Ensure at least one conversation exists; if empty, spawn one via /chat
    const queueButtons = page.locator("[data-testid^='queue-item-']");
    if ((await queueButtons.count()) === 0) {
      await page.goto("/chat/", { waitUntil: "networkidle" });
      await page.click("[data-testid='spawn-ndr-button']");
      await expect(page.locator("[data-testid='chat-input']")).toBeVisible({ timeout: 15000 });
      await page.goto("/", { waitUntil: "networkidle" });
    }

    await expect(queueButtons.first()).toBeVisible({ timeout: 10000 });
    await queueButtons.first().click();

    // Filter controls exist and work
    await page.selectOption("select[aria-label='Filter by attempt number']", "all");
    await page.selectOption("select[aria-label='Filter by reason code']", "all");

    // PII toggle switches label cleanly
    const piiBtn = page.locator("[data-testid='pii-toggle']");
    await expect(piiBtn).toBeVisible();
    await piiBtn.click();
    await expect(piiBtn).toContainText("Mask PII");
    await piiBtn.click();

    // Human takeover flow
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

    // Switch to Timeline and Outbox tabs
    await page.getByRole("button", { name: /Timeline/ }).click();
    await page.getByRole("button", { name: /Idempotency Outbox/ }).click();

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

    await minCodInput.fill(targetMinCod);
    await page.click("[data-testid='save-brand-button']");
    await expect(page.getByText(/Saved policy for Snitch/i)).toBeVisible({ timeout: 10000 });

    // Hard reload and verify persistence
    await page.reload({ waitUntil: "networkidle" });
    await page.locator("[data-testid='brand-item-Snitch']").click();
    await expect(page.locator("#brand-min-cod")).toHaveValue(targetMinCod);

    // Restore original value
    await page.locator("#brand-min-cod").fill(originalMinCod);
    await page.click("[data-testid='save-brand-button']");
    await expect(page.getByText(/Saved policy for Snitch/i)).toBeVisible({ timeout: 10000 });
  });

  test("analytics page renders live scorecard, circuit-breaker, rate cards, and RTO calculator", async ({
    page,
  }) => {
    await page.goto("/analytics/", { waitUntil: "networkidle" });

    await expect(page.getByText("300-Conversation Benchmark Scorecard")).toBeVisible();
    await expect(page.getByText("OpenAI Spend Circuit-Breaker")).toBeVisible();
    await expect(page.getByText("gpt-6.2-sol")).toBeVisible();
    await expect(page.getByText("gpt-6.3-astra")).toBeVisible();
    await expect(page.getByText("gpt-6-luna")).toBeVisible();
    await expect(page.getByText(/Cost per Rescued Shipment/i)).toBeVisible();
    await expect(page.getByText(/0\.115/).first()).toBeVisible();
    await expect(page.getByText(/0\.80/).first()).toBeVisible();
    await expect(page.getByText(/Interactive RTO Savings Calculator/i)).toBeVisible();
  });
});
