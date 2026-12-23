import assert from "node:assert/strict"
import { execFileSync } from "node:child_process"
import { once } from "node:events"
import { existsSync } from "node:fs"
import { cp, mkdir, mkdtemp, readFile, rm, symlink, writeFile } from "node:fs/promises"
import { tmpdir } from "node:os"
import { join, relative, resolve } from "node:path"
import test from "node:test"
import chokidar from "chokidar"

async function workspace(t) {
  const dir = await mkdtemp(join(tmpdir(), "quartz-test-"))
  t.after(() => rm(dir, { recursive: true, force: true }))
  return dir
}

test("production Quartz build omits drafts from HTML, and unlisted pages from search and sitemap", async (t) => {
  // Keep the transpiled cache and the synthetic pages out of the publisher image.
  const cwd = await workspace(t)
  const site = resolve(import.meta.dirname, "..")
  const sources = ["quartz", "quartz.config.ts", "quartz.layout.ts", "package.json", "tsconfig.json"]
  for (const name of sources) {
    await cp(join(site, name), join(cwd, name), { recursive: true })
  }
  await symlink(join(site, "node_modules"), join(cwd, "node_modules"), "dir")
  await mkdir(join(cwd, "content"))
  // slug, front matter, has a page, is listed in the search index and the sitemap
  const pages = [
    ["index", "", true, true],
    ["no-flag", "", true, true],
    ["public-page", "draft: false", true, true],
    ["unlisted", "noindex: true", true, false],
    ["lower-draft", "draft: true", false, false],
    ["title-draft", "draft: True", false, false],
    ["upper-draft", "draft: TRUE", false, false],
  ]
  for (const [slug, flag] of pages) {
    const page = `---\ntitle: ${slug}\ntags: [greenhouse]\n${flag}\n---\nBody of ${slug}\n`
    await writeFile(join(cwd, "content", slug + ".md"), page)
  }
  execFileSync(process.execPath, ["quartz/bootstrap-cli.mjs", "build", "--concurrency=1"], {
    cwd,
    stdio: "inherit",
    timeout: 120_000,
  })

  const output = join(cwd, "public")
  const index = JSON.parse(await readFile(join(output, "static/contentIndex.json"), "utf8"))
  const sitemap = await readFile(join(output, "sitemap.xml"), "utf8")
  for (const [slug, , visible, listed] of pages) {
    const html = join(output, slug + ".html")
    assert.equal(existsSync(html), visible, html)
    assert.equal(Object.hasOwn(index, slug), listed, "search " + slug)
    if (visible) assert.ok((await readFile(html, "utf8")).includes("Body of " + slug))
    if (slug === "index") continue // Quartz simplifies the home page URL to /.
    assert.equal(sitemap.includes("/" + slug), listed, "sitemap " + slug)
  }
  assert.equal(existsSync(join(output, "tags")), false, "tag pages are off")
})

test("Quartz content and CLI source watchers report relative paths", async (t) => {
  const cwd = await workspace(t)
  const source = join(cwd, "layout.ts")
  await writeFile(source, "initial")
  const path = relative(process.cwd(), source)
  // Match the directory watch in build.ts and the explicit file list in cli/handlers.js.
  const content = chokidar.watch(".", {
    cwd,
    ignoreInitial: true,
    persistent: true,
    awaitWriteFinish: { stabilityThreshold: 250 },
  })
  const cli = chokidar.watch([path], { ignoreInitial: true })
  const options = { signal: AbortSignal.timeout(15_000) }
  try {
    await Promise.all([once(content, "ready", options), once(cli, "ready", options)])
    const added = once(content, "add", options)
    await writeFile(join(cwd, "note.md"), "new page")
    assert.equal((await added)[0], "note.md")
    const changed = once(cli, "change", options)
    await writeFile(source, "updated source")
    assert.equal((await changed)[0], path)
  } finally {
    await Promise.all([content.close(), cli.close()])
  }
})
