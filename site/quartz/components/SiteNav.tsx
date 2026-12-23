import { QuartzComponent, QuartzComponentConstructor, QuartzComponentProps } from "./types"
import style from "./styles/siteNav.scss"

// The menu: the pages of deploy/k8s/lab-content in reading order, each with its own title.
const PAGES = [
  "index",
  "greenhouse",
  "climate",
  "record",
  "plants",
  "water",
  "energy",
  "ai",
  "built",
  "data",
  "start/contact",
]

const SiteNav: QuartzComponent = ({ fileData, allFiles }: QuartzComponentProps) => {
  const links = PAGES.flatMap((slug) => {
    const page = allFiles.find((file) => file.slug === slug)
    if (!page) return []
    const current = fileData.slug === slug
    return (
      <li>
        <a
          href={slug === "index" ? "/" : `/${slug}`}
          class={current ? "active" : undefined}
          aria-current={current ? "page" : undefined}
        >
          {slug === "index" ? "Home" : page.frontmatter?.title}
        </a>
      </li>
    )
  })

  return (
    <nav class="site-nav" aria-label="Site navigation">
      <ul class="site-nav__desktop">{links}</ul>
      <details class="site-nav__mobile">
        <summary>
          <span>Menu</span>
          <span class="site-nav__chevron" aria-hidden="true"></span>
        </summary>
        <ul>{links}</ul>
      </details>
    </nav>
  )
}

SiteNav.css = style
SiteNav.afterDOMLoaded = `
document.addEventListener("click", (event) => {
  const target = event.target
  if (!(target instanceof Element)) return
  const link = target.closest(".site-nav__mobile a")
  if (!link) return
  const mobileNav = document.querySelector(".site-nav__mobile")
  if (mobileNav instanceof HTMLDetailsElement) mobileNav.open = false
})

document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return
  const mobileNav = document.querySelector(".site-nav__mobile")
  if (mobileNav instanceof HTMLDetailsElement) mobileNav.open = false
})
`

export default (() => SiteNav) satisfies QuartzComponentConstructor
