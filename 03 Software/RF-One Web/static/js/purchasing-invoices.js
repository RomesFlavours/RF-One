(() => {
const picker=document.getElementById("files");
const camera=document.getElementById("invoice-camera");
const pages=document.getElementById("invoice-page-count");
if(picker && camera) {
  camera.addEventListener("change", () => {
    const list=new DataTransfer();
    Array.from(picker.files||[]).forEach(file=>list.items.add(file));
    Array.from(camera.files||[]).forEach(file=>list.items.add(file));
    picker.files=list.files;
    camera.value="";
    picker.dispatchEvent(new Event("change"));
  });
  picker.addEventListener("change",()=>{
    if(pages) pages.textContent=Array.from(picker.files||[])
        .map((file,i)=>"Page/file "+(i+1)+": "+file.name).join(" · ")
        || "No pages selected.";
  });
}
let dialog=document.getElementById("invoice-zoom");
if(!dialog)return;
const im=dialog.querySelector("img");
const label=dialog.querySelector(".image-label");
let zoom=1;
document.querySelectorAll("[data-invoice-zoom]").forEach(node=>node.addEventListener("click",()=>{
 const image=node.querySelector("img"); if(!image)return;
 im.src=image.src;zoom=1;im.style.width="auto";im.style.transform="scale(1)";
 label.textContent=node.dataset.imageLabel||"Original source crop";
 dialog.showModal();
}));
dialog.querySelector("[data-close]").addEventListener("click",()=>dialog.close());
dialog.querySelector("[data-zoom-in]").addEventListener("click",()=>{
 zoom=Math.min(5,zoom+.25);im.style.transform="scale("+zoom+")";
});
dialog.querySelector("[data-zoom-out]").addEventListener("click",()=>{
 zoom=Math.max(.5,zoom-.25);im.style.transform="scale("+zoom+")";
});
})();
