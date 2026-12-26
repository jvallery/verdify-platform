// SPDX-License-Identifier: MIT
import { readFileSync } from "node:fs";
import { expect, test } from "./support";

test("the lab loads the camera and interactive panel, then follows a theme change", async ({ page }) => {
  const source = readFileSync("../site/quartz/components/GrafanaEmbeds.tsx", "utf8");
  const script = source.match(/GrafanaEmbeds\.afterDOMLoaded\s*=\s*`([\s\S]*?)`/);
  if (!script) throw new Error("Missing lab embed script");

  await page.route("**/lab-test/**", (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/lab-test/camera") {
      return route.fulfill({ contentType: "image/svg+xml", body: '<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"/>' });
    }
    return route.fulfill({ contentType: "text/html", body: path === "/lab-test/panel" ? "chart" : `
      <div class="grafana-embed" data-iframe-src="/lab-test/panel"></div>
      <img class="camera-snapshot" data-camera-src="/lab-test/camera">
    ` });
  });
  await page.goto("/lab-test/home");
  await page.addScriptTag({ content: script[1] });
  const camera = page.locator(".camera-snapshot");
  await expect(camera).toHaveAttribute("loading", "eager");
  await expect(camera).toHaveJSProperty("naturalWidth", 8);
  const panel = page.locator(".grafana-embed iframe");
  await expect(panel).toHaveAttribute("src", /panel\?theme=light$/);
  await expect(page.frameLocator(".grafana-embed iframe").locator("body")).toHaveText("chart");
  await page.evaluate(() => {
    document.documentElement.setAttribute("saved-theme", "dark");
    document.dispatchEvent(new CustomEvent("themechange"));
  });
  await expect(panel).toHaveAttribute("src", /panel\?theme=dark$/);
  await expect(page.getByRole("link", { name: "Open in Grafana" })).toHaveAttribute("href", /panel\?theme=dark$/);
});
