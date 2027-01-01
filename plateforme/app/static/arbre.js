for (const arbre of document.querySelectorAll(".arbre-famille")) {
    const vue = arbre.querySelector("[data-vue-arbre]");
    const commandes = arbre.querySelector("[data-commandes-arbre]");

    function centrer() {
        vue.scrollTo({
            left: Number(vue.dataset.centreX) - vue.clientWidth / 2,
            top: Number(vue.dataset.centreY) - vue.clientHeight / 2,
        });
    }

    for (const bouton of commandes.querySelectorAll("[data-position-arbre]")) {
        bouton.addEventListener("click", () => {
            if (bouton.dataset.positionArbre === "centre") {
                centrer();
            } else {
                const left = bouton.dataset.positionArbre === "ascendants" ? 0 : vue.scrollWidth;
                vue.scrollTo({left, top: 0});
            }
        });
    }

    commandes.hidden = false;
    centrer();
}
