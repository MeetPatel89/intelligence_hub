import { expect, type Locator } from "@playwright/test";

/** An indent must never shift time zero. Even instantaneous events should leave a visible mark. */
export async function checkWaterfall(container: Locator) {
  const axis = await container.locator(".time-axis").boundingBox();
  expect(axis).toBeTruthy();
  const rows = await container.locator(".time-track").evaluateAll(tracks => tracks.map(track => {
    const { left, right } = track.getBoundingClientRect();
    const bar = track.querySelector(".time-bar")?.getBoundingClientRect();
    return { left, right, width: bar?.width, start: bar?.left, end: bar?.right };
  }));
  expect(rows.length).toBeGreaterThan(1);
  for (const row of rows) {
    expect(Math.abs(row.left - axis!.x)).toBeLessThan(1);
    expect(Math.abs(row.right - axis!.x - axis!.width)).toBeLessThan(1);
    if (row.width != null) {
      expect(row.width).toBeGreaterThanOrEqual(2);
      expect(row.start).toBeGreaterThanOrEqual(row.left - 1);
      expect(row.end).toBeLessThanOrEqual(row.right + 1);
    }
  }
}
