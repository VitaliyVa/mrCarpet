import "./index.scss";

// Phones only. The main button of the page (add to cart, go to checkout,
// confirm the order) often sits below the screen, so a bar with the price and
// a copy of that button stays at the bottom until the real one is visible.
//   pastToo: keep the bar after the real button is scrolled away upwards.
//   sync:    refresh the price / size shown in the bar.
export function initStickyBar({ bar, main, sync, pastToo = false }) {
  if (!bar || !main || !("IntersectionObserver" in window)) return null;

  const phone = window.matchMedia("(max-width: 720px)");
  const copy = bar.querySelector(".sticky-bar__btn");
  if (copy?.tagName === "BUTTON") {
    copy.addEventListener("click", () => main.click());
  }

  let offscreen = false;
  const update = () => {
    // A hidden main button (sold out size, empty cart) must not leave its copy.
    const show = phone.matches && offscreen && main.getClientRects().length > 0;
    bar.hidden = !show;
    document.body.classList.toggle("has-sticky-bar", show);
    if (show) sync?.(bar);
  };

  // A strip of the button at the screen edge does not count as visible.
  new IntersectionObserver(
    (entries) => {
      const entry = entries[entries.length - 1];
      offscreen =
        entry.intersectionRatio < 0.6 &&
        (pastToo || entry.boundingClientRect.top > 0);
      update();
    },
    { threshold: [0, 0.6] }
  ).observe(main);

  phone.addEventListener?.("change", update);
  return update;
}
