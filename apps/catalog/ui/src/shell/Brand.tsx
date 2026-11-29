import { Link } from "../ui";

export const PRODUCT_NAME = "Semantic Catalog";

// The approved MetLife logo is supplied by the brand team, not committed from
// metlife.com. Drop it at src/assets/metlife-logo.svg and rebuild: the glob
// resolves to an empty object while the file is absent, so the header shows the
// product name alone until then.
const logos = import.meta.glob<string>("../assets/metlife-logo.svg", { eager: true, query: "?url", import: "default" });
const logo = Object.values(logos)[0];

export function Brand() {
  return <Link path="home" className="brand">
    {logo && <>
      <img className="brand-logo" src={logo} alt="MetLife" />
      <span className="brand-divider" aria-hidden="true" />
    </>}
    <span className="brand-name">{PRODUCT_NAME}</span>
  </Link>;
}
