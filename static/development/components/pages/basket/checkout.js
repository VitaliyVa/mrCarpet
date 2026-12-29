import { initPromocode, restorePromocode } from "./promocode";
import { initNovaPost, getNovaPostData, prefillNovaPost } from "./nova-post";
import { initOrderForm } from "./order-form";
import { initStickyBar } from "../../module/sticky_bar";

const checkboxItems = document.querySelectorAll(".basket__checkbox-item");

document.addEventListener("click", ({ target }) => {
  const accordionTitle = target.closest(".accordion__title");

  if (accordionTitle) {
    const accordionContentBlock = accordionTitle.closest(
      ".accordion_content__block"
    );
    const checkboxInput =
      accordionContentBlock.querySelector(".checkbox__input");

    checkboxInput.checked = true;
    accordionContentBlock.classList.add("active");

    checkboxItems.forEach((item) => {
      if (!item.querySelector(".checkbox__input").checked) {
        item.classList.remove("active");
      }
    });
  }
});

initPromocode();
initNovaPost();
initOrderForm();

// Cart: "Оформити замовлення". Checkout: "Підтвердити".
const updateStickyBar = initStickyBar({
  bar: document.getElementById("basket-sticky-bar"),
  main: document.querySelector(
    ".basket__to-order-btn, .basket__confirm-order-btn"
  ),
  sync: (bar) => {
    const total = document.querySelector(".basket__calculate-total-price-value");
    if (total) bar.querySelector("b").textContent = total.textContent.trim();
  },
});
const totalRow = document.querySelector(".basket__calculate-total-price");
if (updateStickyBar && totalRow) {
  // Quantity, removal and promocode change the total while the bar is on.
  new MutationObserver(updateStickyBar).observe(totalRow, {
    subtree: true,
    childList: true,
    characterData: true,
  });
}

document.addEventListener("DOMContentLoaded", () => {
  restorePromocode();

  const saved = window.__CHECKOUT_USER__;
  if (saved && typeof saved === "object") {
    prefillNovaPost({
      name: saved.name || "",
      email: saved.email || "",
      phone: saved.phone || "",
      city: saved.city || "",
      settlementRef: saved.settlementRef || "",
      warehouseId: saved.warehouseId || "",
      warehouseTitle: saved.warehouseTitle || "",
      warehouseRef: saved.warehouseRef || "",
    });
  }
});

export { getNovaPostData };
