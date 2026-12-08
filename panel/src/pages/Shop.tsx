import { useEffect, useMemo, useRef, useState } from "react";
import { api, type ShopItem } from "../api";
import { Badge, DataTable, EmptyState, ErrorState, LoadingState, Modal,
  PageHeader, SearchInput, SectionCard, Select, Toast } from "../components/ui";

const CATEGORIES: Record<string,string> = { icons:"Значки", tags:"Теги", color_roles:"Цветные роли", services:"Услуги", roles:"Роли" };
const RARITIES = ["basic", "premium", "elite", "special"];
const COSMETICS = ["color", "icon", "tag"];
const TYPES = ["cosmetic", "role", "service"];
const EMPTY: Partial<ShopItem> = { id:"", name:"", description:"", price:0,
  category:"icons", rarity:"basic", is_sellable:true, is_active:true,
  cosmetic_type:"icon", value:"", item_type:"cosmetic", role_id:null, required_level:0 };
type Edit = { isNew:boolean; item:Partial<ShopItem>; original?:ShopItem };
type Pending = { item:ShopItem; action:"hide"|"show"|"archive" };

export default function Shop() {
  const [items,setItems] = useState<ShopItem[]>([]);
  const [canManage,setCanManage] = useState(false);
  const [all,setAll] = useState(false);
  const [editing,setEditing] = useState<Edit|null>(null);
  const [pending,setPending] = useState<Pending|null>(null);
  const [err,setErr] = useState("");
  const [toast,setToast] = useState<string|null>(null);
  const [loading,setLoading] = useState(true);
  const [busy,setBusy] = useState(false);
  const lock = useRef(false);
  const seq = useRef(0);
  const [q,setQ] = useState("");
  const [cat,setCat] = useState("");
  const load = async (includeInactive = all) => {
    const ticket = ++seq.current;
    setLoading(true);
    try {
      const r = await api.shopItems(includeInactive);
      if (ticket === seq.current) { setItems(r.items); setCanManage(r.can_manage === true); }
    } catch(e) {
      if(ticket === seq.current) { setErr(String(e)); setCanManage(false); }
    } finally { if(ticket === seq.current) setLoading(false); }
  };
  useEffect(() => { setErr(""); void load(all); return () => { ++seq.current; }; }, [all]);
  const filtered = useMemo(() => items.filter(i => (!cat || (cat === "archive" ? i.retired : !i.retired && i.category===cat)) &&
    `${i.name} ${i.id}`.toLowerCase().includes(q.trim().toLowerCase())),[items,cat,q]);
  const patch = (p:Partial<ShopItem>) => setEditing(e => e ? {...e,item:{...e.item,...p}} : e);
  const edit = (i:ShopItem) => { if (canManage && !i.retired && !busy && !loading) { setErr(""); setEditing({isNew:false,item:{...i},original:i}); } };
  const run = async (fn:()=>Promise<unknown>, msg:string, close:()=>void) => {
    if (lock.current || !canManage) return;
    lock.current = true; setBusy(true); setErr("");
    try { await fn(); close(); setToast(msg); }
    catch(e) { setErr(`${String(e)}. Проверьте состояние каталога перед повтором.`); }
    finally { await load(); lock.current=false; setBusy(false); }
  };
  const save = () => {
    if(!editing || busy) return;
    const {isNew,item,original}=editing;
    if(!item.name?.trim() || !Number.isSafeInteger(item.price) || (item.price ?? -1)<0 || !Number.isSafeInteger(item.required_level) || (item.required_level ?? -1)<0) { setErr("Проверьте название, цену и уровень."); return; }
    if(isNew && !/^[a-z0-9][a-z0-9_-]{0,99}$/.test(item.id || "")) { setErr("ID : латиница, цифры, _ или -"); return; }
    if(item.item_type === "role" && !/^\d{1,19}$/.test(String(item.role_id ?? ""))) { setErr("Укажите точный Discord Role ID."); return; }
    // Required fields for the existing PUT contract, plus changed editable fields only.
    const body:Partial<ShopItem>={name:item.name,price:item.price,category:item.category};
    const keys=["description","rarity","is_sellable","is_active","cosmetic_type","value","item_type","role_id","required_level"] as const;
    Object.assign(body,Object.fromEntries(keys.filter(k=>isNew || item[k]!==original?.[k]).map(k=>[k,item[k]])));
    if(isNew) body.id=item.id;
    void run(()=>isNew?api.shopCreate(body):api.shopUpdate(item.id!,body),isNew?"Товар создан":"Товар обновлён",()=>setEditing(null));
  };
  const confirm=()=>{ if(!pending) return; const {item,action}=pending;
    void run(()=>action==="hide"?api.shopHide(item.id):action==="show"?api.shopShow(item.id):api.shopDelete(item.id),"Каталог обновлён",()=>setPending(null)); };
  const it=editing?.item;
  return <>
    <PageHeader title="Магазин" subtitle="Каталог товаров и услуг ・ архив без удаления покупок"
      actions={canManage && <button className="btn" disabled={busy||loading} onClick={()=>{setErr("");setEditing({isNew:true,item:{...EMPTY}});}}>+ Товар</button>} />
    <SectionCard><div className="cc-row">
      <SearchInput value={q} onChange={setQ} placeholder="Название или ID…" />
      <Select value={cat} onChange={setCat} placeholder="Категория" options={[...Object.entries(CATEGORIES).map(([value,label])=>({value,label})),...(all?[{value:"archive",label:"Выведенные системы"}]:[])]} />
      <label className="cc-muted cc-small"><input type="checkbox" checked={all} disabled={busy} onChange={e=>{setCat("");setAll(e.target.checked);}}/> Скрытые и архив</label>
      <button className="btn secondary" disabled={busy||loading} onClick={()=>{setErr("");void load();}}>Обновить</button>
    </div></SectionCard>
    {!canManage&&!loading&&<p className="cc-muted">Доступ только для просмотра. Изменения доступны владельцу бота.</p>}
    {err&&<div className="error-box" role="alert">{err}</div>}
    <SectionCard title={`Товаров : ${filtered.length}`} padded={false}>
      {loading?<LoadingState/>:err&&!items.length?<ErrorState message={err} onRetry={()=>{setErr("");void load();}}/>:
      <DataTable rows={filtered} keyOf={i=>i.id} onRowClick={edit} empty={<EmptyState title="Нет товаров"/>} columns={[
        {key:"name",label:"Товар",render:i=><span><strong>{i.name}</strong><div className="cc-muted cc-small">{i.id}</div></span>},
        {key:"category",label:"Категория",render:i=>CATEGORIES[i.category]??i.category},
        {key:"price",label:"Монеты",align:"right",render:i=>i.price.toLocaleString("ru-RU")},
        {key:"rarity",label:"Редкость"},
        {key:"active",label:"Статус",render:i=><Badge tone={i.retired?"muted":i.is_active?"ok":"muted"}>{i.retired?(i.is_active?"Выведен ・ не скрыт в БД":"Архив"):i.is_active?"Активен":"Скрыт"}</Badge>},
        {key:"actions",label:"",render:i=>canManage&&<span className="cc-row" onClick={e=>e.stopPropagation()}>
          {!i.retired&&<button className="btn secondary" disabled={busy} onClick={()=>edit(i)}>Изменить</button>}
          {(i.is_active||!i.retired)&&<button className="btn secondary" disabled={busy} onClick={()=>{setErr("");setPending({item:i,action:i.is_active?"hide":"show"});}}>{i.is_active?"Скрыть":"Показать"}</button>}
          {i.is_active&&!i.retired&&<button className="btn secondary" disabled={busy} onClick={()=>{setErr("");setPending({item:i,action:"archive"});}}>В архив</button>}
        </span>}
      ]}/>}
    </SectionCard>
    <Modal open={!!editing} onClose={()=>{if(!busy)setEditing(null);}} title={editing?.isNew?"Новый товар":`Товар : ${it?.id??""}`} wide footer={<><button className="btn secondary" disabled={busy} onClick={()=>setEditing(null)}>Отмена</button><button className="btn" disabled={busy||!canManage} onClick={save}>Сохранить</button></>}>
      {it&&<div className="cc-form-grid">
        {err&&<div className="error-box cc-span">{err}</div>}
        <label className="cc-field">ID<input className="cc-input" value={it.id??""} disabled={busy||!editing?.isNew} onChange={e=>patch({id:e.target.value})}/></label>
        <label className="cc-field">Название<input className="cc-input" value={it.name??""} disabled={busy} onChange={e=>patch({name:e.target.value})}/></label>
        <label className="cc-field">Категория<select className="cc-input" value={it.category} disabled={busy} onChange={e=>patch({category:e.target.value})}>{Object.entries(CATEGORIES).map(([v,l])=><option key={v} value={v}>{l}</option>)}</select></label>
        <label className="cc-field">Цена (монеты)<input className="cc-input" type="number" min="0" value={it.price??0} disabled={busy} onChange={e=>patch({price:e.target.valueAsNumber})}/></label>
        <label className="cc-field">Редкость<select className="cc-input" value={it.rarity} disabled={busy} onChange={e=>patch({rarity:e.target.value})}>{RARITIES.map(v=><option key={v}>{v}</option>)}</select></label>
        <label className="cc-field">Тип<select className="cc-input" value={it.item_type} disabled={busy} onChange={e=>patch({item_type:e.target.value})}>{TYPES.map(v=><option key={v}>{v}</option>)}</select></label>
        <label className="cc-field">Косметика<select className="cc-input" value={it.cosmetic_type} disabled={busy} onChange={e=>patch({cosmetic_type:e.target.value})}>{COSMETICS.map(v=><option key={v}>{v}</option>)}</select></label>
        <label className="cc-field">Значение<input className="cc-input" value={it.value??""} disabled={busy} onChange={e=>patch({value:e.target.value})}/></label>
        <label className="cc-field">Мин. уровень<input className="cc-input" type="number" min="0" value={it.required_level??0} disabled={busy} onChange={e=>patch({required_level:e.target.valueAsNumber})}/></label>
        {it.item_type==="role"&&<label className="cc-field">Discord Role ID<input className="cc-input" type="text" inputMode="numeric" value={it.role_id??""} disabled={busy} onChange={e=>patch({role_id:e.target.value||null})}/></label>}
        <label className="cc-field cc-span">Описание<textarea className="cc-input" value={it.description??""} disabled={busy} onChange={e=>patch({description:e.target.value})}/></label>
        <div className="cc-row cc-span"><label><input type="checkbox" checked={!!it.is_active} disabled={busy} onChange={e=>patch({is_active:e.target.checked})}/> Активен</label><label><input type="checkbox" checked={!!it.is_sellable} disabled={busy} onChange={e=>patch({is_sellable:e.target.checked})}/> Продаваемый</label></div>
        {!editing?.isNew&&<p className="cc-muted cc-small cc-span">REP : {it.rep_price??"по текущему тарифу"}. Существующие дополнительные настройки сохраняются.</p>}
      </div>}
    </Modal>
    <Modal open={!!pending} onClose={()=>{if(!busy)setPending(null);}} title="Подтвердить действие" footer={<><button className="btn secondary" disabled={busy} onClick={()=>setPending(null)}>Отмена</button><button className="btn" disabled={busy||!canManage} onClick={confirm}>Подтвердить</button></>}>
      <p>{pending?.action==="show"?"Показать":pending?.action==="archive"?"Архивировать":"Скрыть"} : {pending?.item.name}?</p><p className="cc-muted">Покупки, история и записи инвентаря сохраняются.</p>{err&&<div className="error-box">{err}</div>}
    </Modal><Toast message={toast} onDone={()=>setToast(null)}/>
  </>;
}
