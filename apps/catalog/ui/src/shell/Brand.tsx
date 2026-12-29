import { Link } from "../ui";

export const PRODUCT_NAME = "Semantic Catalog";

// A deployment's own logo is not in the repository. It is read from the brand folder beside src, which git
// ignores: logo.svg, and name.txt with what the logo stands for, which is its text alternative. Both globs
// resolve to nothing while a file is absent, so the header shows the product name alone until then.
const logos = import.meta.glob<string>("../../brand/logo.svg", { eager: true, query: "?url", import: "default" });
const names = import.meta.glob<string>("../../brand/name.txt", { eager: true, query: "?raw", import: "default" });
const logo = Object.values(logos)[0];
const logoName = (Object.values(names)[0] || "").trim();

export function Brand() {
  return <Link path="home" className="brand">
    {logo && <>
      <img className="brand-logo" src={logo} alt={logoName} />
      <span className="brand-divider" aria-hidden="true" />
    </>}
    <span className="brand-name">{PRODUCT_NAME}</span>
  </Link>;
}
