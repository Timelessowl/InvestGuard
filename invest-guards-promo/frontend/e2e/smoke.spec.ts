import { expect, test, type Page } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";
import { mockApi } from "./fixtures";

async function noSeriousViolations(page: Page, selector: string) {
  const result = await new AxeBuilder({ page }).include(selector).analyze();
  const serious = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(serious.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`)).toEqual([]);
}

test("shell and queue with the new filters", async ({ page }) => {
  await mockApi(page);
  await page.goto("/queue");
  await expect(page.getByRole("navigation", { name: "Основная навигация" }).getByRole("link", { name: /События/ })).toBeVisible();
  await expect(page.getByRole("button", { name: /ООО «Тестовый завод»/ }).first()).toBeVisible();
  await expect(page.getByText("потенциал 57").first()).toBeVisible();
  await page.getByLabel("Инвестпотенциал").selectOption("low");
  await expect(page.getByText("Подходящих проектов нет")).toBeVisible();
  await expect(page).toHaveURL(/rating=low/);
  await page.getByRole("button", { name: "Показать все проекты" }).click();
  // The URL is the state of the filters: the router updates the checkbox a tick after the click.
  await page.getByLabel(/С препятствиями/).click();
  await expect(page.getByLabel(/С препятствиями/)).toBeChecked();
  await expect(page).toHaveURL(/barriers=1/);
  await expect(page.getByText("1 проект из 1")).toBeVisible();
  await noSeriousViolations(page, "main");
});

test("card shows intent factors, barriers and the activity history", async ({ page }) => {
  await mockApi(page);
  await page.goto("/queue?case=INV-1000");
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("heading", { name: "Признаки инвестиционного намерения" })).toBeVisible();
  await expect(dialog.getByText("Инфраструктурные препятствия")).toBeVisible();
  await expect(dialog.getByRole("heading", { name: /Препятствия реализации проекта/ })).toBeVisible();
  await expect(dialog.getByText("Серьёзность 62")).toBeVisible();
  await expect(dialog.getByRole("heading", { name: /История инвестиционной активности/ })).toBeVisible();
  await expect(dialog.getByRole("button", { name: "Пояснить с ИИ" })).toBeDisabled();
  await noSeriousViolations(page, ".intent-panel");
  await noSeriousViolations(page, ".barriers-panel");
});

test("event feed: filters in the address, detail drawer, review queue", async ({ page }) => {
  await mockApi(page);
  await page.goto("/events");
  await expect(page.getByRole("heading", { name: "Лента событий" })).toBeVisible();
  await expect(page.getByText("Событий: 2")).toBeVisible();
  await page.getByRole("button", { name: "Нужна проверка аналитика" }).click();
  await expect(page).toHaveURL(/processing=review/);
  await expect(page.getByText("Событий: 1")).toBeVisible();
  await page.goto("/events?event=2");
  const drawer = page.getByRole("dialog");
  await expect(drawer.getByRole("heading", { name: "Отказ в присоединении 5 МВт" })).toBeVisible();
  await expect(drawer.getByRole("link", { name: /INV-1000/ })).toBeVisible();
  await expect(drawer.getByRole("button", { name: "Проверить правилами заново" })).toBeEnabled();
  await noSeriousViolations(page, "dialog");
});

test("sources are grouped and show what needs access", async ({ page }) => {
  await mockApi(page);
  await page.goto("/sources");
  await expect(page.getByRole("heading", { name: "Ресурсоснабжающие организации" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Кадровые сигналы" })).toBeVisible();
  await expect(page.getByText("нужен ключ или доступ")).toHaveCount(1);
  await expect(page.getByRole("link", { name: "События источника" }).first()).toHaveAttribute("href", /\/events\?source=/);
});

test("empty installation: zeros and explanations, not sample values", async ({ page }) => {
  await mockApi(page, { empty: true });
  await page.goto("/events");
  await expect(page.getByRole("heading", { name: "Событий пока нет" })).toBeVisible();
  await page.goto("/analytics");
  await expect(page.getByText("Препятствий в данных нет.")).toBeVisible();
  await expect(page.getByText("Пример · фиксированные значения", { exact: false })).toBeVisible();
  await noSeriousViolations(page, "main");
});
