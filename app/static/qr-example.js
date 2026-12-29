const paper = document.querySelector('.qr-paper')
function fitExample() {
  const page = paper.querySelector('.invoice-document')
  paper.style.setProperty('--paper-scale', Math.min(
    paper.clientWidth / page.offsetWidth, paper.clientHeight / page.offsetHeight
  ))
}
new ResizeObserver(fitExample).observe(paper)
fitExample()
