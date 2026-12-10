import {Component, signal, computed} from '@angular/core';
import {bootstrapApplication} from '@angular/platform-browser';
import {FormsModule} from '@angular/forms';

interface Application {kind?:string; builtin?:boolean; id:string; name:string; description:string; category:string; url:string; source:string; favicon:string; screenshots:string[]; linux_available:string; changelog:string; upstream_version:string|null; upstream_release_url:string|null; revision:number; status:string; license?:string;}
interface Correction {kind:string; app:string; name:string; reference:string; field:string; proposed:string; evidence:string; reason:string;}
interface Difference {id:string; name:string; fields?:Record<string, {before:unknown; after:unknown}>;}
interface Changes {added:Difference[]; changed:Difference[]; removed:Difference[];}
interface Publication {active:number; changes:Changes; token:string; rollback:{revision:number; changes:Changes}|null;}
interface CatalogResult {id:string;key:string;name:string;kind:string;reference:string;category:string;provider:string;format:string;}
interface DiscoverPage {total:number;page:number;pages:number;categories:string[];formats:string[];apps:CatalogResult[];}
interface ConditionRecord {kind:string;date:string;publisher:string;summary:string;source:string;}
const empty=():Application=>({id:'',name:'',description:'',category:'Produtividade',url:'https://',source:'https://',favicon:'https://',screenshots:[],linux_available:'unknown',changelog:'',upstream_version:null,upstream_release_url:null,revision:0,status:'draft'});
const correction=(kind='',app='',name='',reference=''):Correction=>({kind,app,name,reference,field:'name',proposed:'',evidence:'',reason:''});

@Component({selector:'catalog-root',standalone:true,imports:[FormsModule],template:`
<div class="shell" [class.public-store]="!user()"><aside><div class="brand"><span class="brandmark"><img src="/assets/linuxbr-symbol.svg" width="42" height="42" alt=""></span><div>Linux BR<small>{{user()?'Gerenciamento de aplicativos':'Loja de aplicativos'}}</small></div></div>
<a class="home-link" href="/">← Conheça o Linux BR</a><a class="home-link" href="https://github.com/victoremerick/linuxbr/releases" target="_blank" rel="noopener noreferrer">Versões e Releases ↗</a><nav aria-label="Seções"><button [class.selected]="tab()==='catalog'" (click)="tab.set('catalog')">▦ &nbsp; Aplicativos</button>
@if(user()){<button [class.selected]="tab()==='checks'" (click)="openChecks()">✓ &nbsp; Verificações</button><button [class.selected]="tab()==='audit'" (click)="openAudit()">◷ &nbsp; Histórico</button><button [class.selected]="tab()==='submissions'" (click)="openSubmissions()">☆ &nbsp; Sugestões</button>}
@else{<button [class.selected]="tab()==='discovery'" (click)="openDiscovery(discovery()?.page||1)">Catálogo ampliado</button>}
<button [class.selected]="tab()==='source'" (click)="sourceInfo()">⇄ &nbsp; Conectar à Loja</button></nav>
<div class="aside-bottom">@if(user()){<strong>{{user()}}</strong><small>{{role()==='admin'?'Administrador':'Editor'}}</small><button (click)="logout()">Sair da conta</button>}@else{<button (click)="tab.set('login')">Entrar para administrar</button>}<p>Perfis e contas dos webapps ficam no seu computador.</p></div></aside>
<main><header><div><p class="eyebrow">CATÁLOGO DE APLICATIVOS</p><h1>{{heading()}}</h1><p class="subtitle">{{user()?'Revisão e publicação de aplicativos web.':'Programas Linux, aplicativos web e opções Windows / Wine.'}}</p></div>
@if(user() && tab()==='catalog'){<div class="actions"><button (click)="newApp()">＋ Novo aplicativo</button>@if(role()==='admin'){<button class="primary" [disabled]="busy()" (click)="openPublication()">Revisar publicação</button>}</div>}</header>
@if(message()){<div role="status" class="notice">{{message()}}</div>}
@if(tab()==='catalog'){
@if(user()){<section class="summary"><article><strong>{{apps().length}}</strong><span>Aplicativos no catálogo</span></article><article><strong>{{published()}}</strong><span>{{user()?'Prontos para publicação':'Disponíveis'}}</span></article><article><strong>Contas separadas</strong><span>Seus perfis permanecem locais</span></article></section>}@else{<p class="catalog-count">{{apps().length}} aplicativos para explorar · Linux, web e Windows / Wine</p>}
<div class="toolbar"><input aria-label="Pesquisar aplicativos" placeholder="Pesquisar por nome, categoria ou finalidade" [(ngModel)]="search"><select aria-label="Tipo de aplicativo" [(ngModel)]="kind"><option value="">Todos os tipos</option><option value="linux">Linux</option><option value="web">Aplicativos web</option><option value="windows">Windows / Wine</option></select><select aria-label="Categoria" [(ngModel)]="category"><option value="">Todas as categorias</option>@for(c of categories();track c){<option>{{c}}</option>}</select><button (click)="load()" [disabled]="busy()">Atualizar</button></div>
<div class="grid">@for(app of filtered();track app.id){<article class="card"><div class="app-top"><div class="app-icon"><span>{{app.name.slice(0,1)}}</span><img [src]="app.favicon" alt="" loading="lazy" referrerpolicy="no-referrer" (error)="imageFailed($event)"></div><span class="badge">{{app.builtin?(app.kind==='windows'?'Windows / Wine':'Linux'):statusName(app.status)}}</span></div><h2>{{app.name}}</h2><p>{{app.description}}</p><div class="metadata">{{app.category}} @if(!app.builtin){ · Revisão {{app.revision}}}</div><div class="install-actions"><a class="install-link" [href]="installLink(app)" (click)="installMessage()">Abrir na Loja Linux BR</a></div><div class="card-bottom"><a [href]="app.url" target="_blank" rel="noopener noreferrer">Abrir site ↗</a>@if(user()){<button (click)="edit(app)">Gerenciar</button>}@else{<button (click)="newCorrection(app)">Sugerir correção</button>}</div></article>}@empty{<div class="empty"><h2>Nenhum aplicativo encontrado</h2><p>Altere a pesquisa ou adicione o primeiro aplicativo.</p></div>}</div>
@if(!user()){<button class="suggest" (click)="newApp(true)">Sugerir um aplicativo</button>}
}
@if(tab()==='discovery'){
  <form class="toolbar" (ngSubmit)="openDiscovery(1,true)">
    <input aria-label="Pesquisar no catálogo ampliado" placeholder="Pesquisar por nome ou fonte" maxlength="100" name="query" [(ngModel)]="discoveryQuery">
    <select aria-label="Plataforma" name="platform" [(ngModel)]="discoveryKind"><option value="">Todas as plataformas</option><option value="linux">Linux</option><option value="windows">Windows</option><option value="web">Web</option></select>
    <select aria-label="Formato" name="format" [(ngModel)]="discoveryFormat"><option value="">Todos os formatos</option>@for(format of discovery()?.formats||[];track format){<option>{{format}}</option>}</select>
    <select aria-label="Categoria" name="category" [(ngModel)]="discoveryCategory"><option value="">Todas as categorias</option>@for(label of discovery()?.categories||[];track label){<option>{{label}}</option>}</select>
    <button class="primary" [disabled]="busy()">Pesquisar</button>
  </form>
  @if(discovery();as page){
    <p role="status" class="catalog-count">{{page.total.toLocaleString('pt-BR')}} resultados · Página {{page.page}} de {{page.pages}}</p>
    <div class="grid">@for(app of page.apps;track app.key){
      <article class="card">
        <div class="app-top"><div class="app-icon" aria-hidden="true"><span>{{app.name.slice(0,1)}}</span>@if(app.kind==='web'){<img [src]="discoveryIcon(app)" alt="" loading="lazy" referrerpolicy="no-referrer" (error)="imageFailed($event)">}</div><span class="badge">{{app.format}}</span></div>
        <h2>{{app.name}}</h2><p>{{app.provider}} · {{app.category}}<br>Descoberto no catálogo. Consulte a fonte e a compatibilidade.</p>
        @if(conditionsFor(app);as history){
          @if(history.length){<details class="conditions"><summary>Mudanças de licença e cobrança</summary>
            @for(change of history;track change.date){<p><strong>{{change.kind}} · {{formatDate(change.date)}}</strong><br>{{change.summary}}<br><a [href]="change.source" target="_blank" rel="noopener noreferrer">Publicação de {{change.publisher}} ↗</a></p>}
          </details>}
        }
        <div class="install-actions"><a class="install-link" [href]="discoveryLink(app)" (click)="installMessage()">Abrir na Loja Linux BR</a></div>
        <div class="card-bottom"><a [href]="app.reference" target="_blank" rel="noopener noreferrer">Consultar fonte ↗</a><button (click)="correctDiscovery(app)">Sugerir correção</button></div>
      </article>
    }@empty{<div class="empty"><h2>Nenhuma ficha encontrada</h2><p>Altere o termo ou os filtros da pesquisa.</p></div>}</div>
    @if(page.pages>1){<div class="browser-pages" aria-label="Páginas do catálogo"><button [disabled]="busy()||page.page===1" (click)="openDiscovery(page.page-1)">Anterior</button><button [disabled]="busy()||page.page===page.pages" (click)="openDiscovery(page.page+1)">Próxima</button></div>}
  }@else if(busy()){<p class="catalog-count" role="status">Consultando catálogo…</p>}
}
@if(tab()==='login'){<form class="panel login" (ngSubmit)="login()"><h2>Entre na administração</h2><label>Usuário<input name="username" autocomplete="username" [(ngModel)]="username" required></label><label>Senha<input name="password" autocomplete="current-password" type="password" [(ngModel)]="password" required></label><button class="primary" [disabled]="busy()">Entrar</button></form>}
@if(tab()==='edit'){
<form class="panel editor" (ngSubmit)="save()"><div class="form-head"><h2>{{suggesting?'Sugerir aplicativo':draft.revision?'Editar aplicativo':'Novo aplicativo'}}</h2><button type="button" (click)="tab.set('catalog')">Cancelar</button></div>
<div class="columns"><label>Identificador<input name="id" [(ngModel)]="draft.id" [readonly]="draft.revision>0" pattern="[a-z0-9][a-z0-9._-]{0,79}" required></label><label>Nome<input name="name" [(ngModel)]="draft.name" maxlength="120" required></label><label>Categoria<input name="category" [(ngModel)]="draft.category" required></label><label>Disponível para Linux<select name="linux" [(ngModel)]="draft.linux_available"><option value="unknown">Não confirmado</option><option value="yes">Sim</option><option value="no">Não</option></select></label></div>
<label>Descrição<textarea name="description" [(ngModel)]="draft.description" maxlength="2000" required></textarea></label>
<div class="columns"><label>Página inicial HTTPS<input name="url" type="url" [(ngModel)]="draft.url" required></label><label>Site oficial de referência<input name="source" type="url" [(ngModel)]="draft.source" required></label><label>Favicon HTTPS<input name="favicon" type="url" [(ngModel)]="draft.favicon" required></label><label>Capturas de tela (uma URL por linha)<textarea name="screenshots" [(ngModel)]="screenshots"></textarea></label></div>
<label>O que mudou nesta revisão<textarea name="changelog" [(ngModel)]="draft.changelog" maxlength="4000"></textarea></label>
<label>Licença informada pelo fornecedor<input name="license" maxlength="240" [(ngModel)]="draft.license"></label>
<fieldset><legend>Versão anunciada pelo fornecedor — opcional</legend><p>Preencha somente quando houver uma publicação oficial. Uma mudança no site não comprova uma nova versão.</p><div class="columns"><label>Versão<input name="upstream" [(ngModel)]="draft.upstream_version"></label><label>Publicação oficial<input name="release" type="url" [(ngModel)]="draft.upstream_release_url"></label></div></fieldset>
@if(user()){<label>Estado<select name="status" [(ngModel)]="draft.status"><option value="draft">Rascunho</option>@if(role()==='admin'){<option value="published">Aprovado para publicação</option><option value="disabled">Desativado</option>}</select></label>}
<div class="form-actions">@if(draft.revision && user()){<button type="button" (click)="verify(draft.id)" [disabled]="busy()">Verificar site</button>}<button class="primary" [disabled]="busy()">{{suggesting?'Enviar sugestão':'Salvar revisão'}}</button></div></form>
}
@if(tab()==='source'){<section class="panel"><h2>Adicionar esta fonte à Loja Linux BR</h2><p>Use o endereço de descoberta e confira a impressão digital com o administrador antes de confiar na fonte.</p><label>Endereço<input readonly [value]="apiUrl+'?action=discovery'"></label><label>Impressão digital da chave<input readonly [value]="fingerprint()"></label><p>O catálogo é assinado. As atualizações do cadastro não apagam sessões ou perfis dos seus aplicativos.</p></section>}
@if(tab()==='audit'){<section class="panel"><h2>Últimas atividades</h2><table><thead><tr><th>Quando</th><th>Conta</th><th>Ação</th><th>Registro</th></tr></thead><tbody>@for(event of events();track event.id){<tr><td>{{event.created_at}}</td><td>{{event.actor}}</td><td>{{event.action}}</td><td>{{event.subject}}</td></tr>}</tbody></table></section>}
@if(tab()==='checks'){<section class="panel"><h2>Disponibilidade dos sites</h2><p>Alterações detectadas precisam de revisão. Nenhum redirecionamento muda automaticamente o aplicativo instalado.</p>@for(check of checks();track check.app_id){<article class="check"><strong>{{check.app_id}}</strong><span>{{check.checked_at}}</span><span>{{check.result.available?'Disponível':'Indisponível'}} · HTTP {{check.result.http_status}}</span>@if(check.result.review_required){<span class="badge">Revisão necessária</span>}<button (click)="verify(check.app_id)" [disabled]="busy()">Verificar novamente</button></article>}@empty{<p>Ainda não há verificações. Abra um aplicativo e escolha Verificar site.</p>}</section>}
@if(tab()==='correct'){
<form class="panel editor" (ngSubmit)="sendCorrection()">
  <div class="form-head"><h2>Corrigir ficha de aplicativo</h2><button type="button" (click)="tab.set(correctionBack)">Cancelar</button></div>
  <p>Informe o que deve mudar e inclua uma página pública que confirme a correção.</p>
  <label>Aplicativo<input name="name" [ngModel]="fix.name" readonly></label>
  <label>Campo a corrigir<select name="field" [(ngModel)]="fix.field"><option value="name">Nome</option><option value="license">Licença</option><option value="link">Link</option></select></label>
  <label>Informação correta<input name="proposed" [type]="fix.field==='link'?'url':'text'" [attr.maxlength]="fix.field==='link'?2048:240" [(ngModel)]="fix.proposed" required></label>
  <label>Endereço da evidência<input name="evidence" type="url" maxlength="2048" [(ngModel)]="fix.evidence" required></label>
  <label>Motivo<input name="reason" maxlength="1000" [(ngModel)]="fix.reason" required></label>
  <button class="primary" [disabled]="busy()">Enviar correção</button>
</form>}
@if(tab()==='submissions'){<section class="panel"><h2>Sugestões recebidas</h2>
  @for(item of submissions();track item.id){
    @if(item.document.type==='correction'){
      <article class="submission"><h3>{{item.document.name}} · {{fieldName(item.document.field)}}</h3>
      <p>{{item.document.app}} · {{item.created_at}} · {{stateName(item.state)}}</p>
      <p><strong>Correção proposta.</strong> {{item.document.proposed}}</p><p>{{item.document.reason}}</p>
      <a [href]="item.document.evidence" target="_blank" rel="noopener noreferrer">Abrir evidência ↗</a>
      @for(step of item.document.history;track step.at){<p>{{stateName(step.state)}} · {{step.at}} · {{step.actor}}<br>{{step.reason}}</p>}
      @if(item.state==='pending' && role()==='admin'){
        @if(reviewId===item.id){
          <label>Motivo da decisão<input maxlength="1000" [(ngModel)]="decision"></label>
          <div class="actions"><button [disabled]="busy()||!decision.trim()" (click)="decide(item.id,'accepted')">Aceitar</button><button [disabled]="busy()||!decision.trim()" (click)="decide(item.id,'rejected')">Rejeitar</button><button (click)="reviewId=null">Cancelar</button></div>
        }@else{<button (click)="reviewId=item.id;decision=''">Revisar correção</button>}
      }</article>
    }@else{
      <article class="check"><strong>{{item.document.name}}</strong><span>{{item.document.url}}</span><span>{{stateName(item.state)}}</span>@if(item.state==='pending' && role()==='admin'){<button (click)="reviewSuggestion(item)">Revisar cadastro</button><button (click)="rejectSuggestion(item)">Rejeitar</button>}</article>
    }
  }@empty{<p>Nenhuma sugestão recebida.</p>}
</section>}
@if(tab()==='publication'){<section class="panel">
  <div class="form-head"><h2>Alterações a publicar</h2><button (click)="tab.set('catalog')">Voltar ao catálogo</button></div>
  @if(publication();as batch){
    <p>{{batch.active?'Revisão ativa '+batch.active:'Primeira publicação do catálogo'}}</p>
    @for(group of groups(batch.changes);track group.label){
      <details [open]="group.rows.length>0"><summary>{{group.label}} ({{group.rows.length}})</summary>
        @for(row of group.rows;track row.id){
          <div class="publication-change"><strong>{{row.name}}</strong>
            @for(field of fields(row);track field.key){<p><strong>{{fieldName(field.key)}}.</strong> {{field.before}} → {{field.after}}</p>}
          </div>
        }
      </details>
    }
    <div class="actions"><button class="primary" [disabled]="busy()" (click)="publish(batch.token)">Publicar lote revisado</button><button [disabled]="busy()" (click)="openPublication()">Atualizar prévia</button></div>
    @if(batch.rollback;as rollback){
      <section class="restore"><h3>Reativar revisão {{rollback.revision}}</h3>
        <p>O catálogo recebe uma nova revisão assinada com o conteúdo anterior.</p>
        @for(group of groups(rollback.changes);track group.label){
          <details><summary>{{group.label}} ({{group.rows.length}})</summary>
            @for(row of group.rows;track row.id){
              <div class="publication-change"><strong>{{row.name}}</strong>
                @for(field of fields(row);track field.key){<p><strong>{{fieldName(field.key)}}.</strong> {{field.before}} → {{field.after}}</p>}
              </div>
            }
          </details>
        }
        <button [disabled]="busy()" (click)="restore(batch.active,rollback.revision)">Reativar revisão anterior</button>
      </section>
    }
  }
</section>}
</main></div>`})
class App {
  apiUrl=new URL('../api.php',document.baseURI).href;
  tab=signal(location.pathname.startsWith('/admin')?'login':'catalog');user=signal<string|null>(null);role=signal<string|null>(null);busy=signal(false);message=signal('');apps=signal<Application[]>([]);
  events=signal<any[]>([]);checks=signal<any[]>([]);submissions=signal<any[]>([]);fingerprint=signal('');
  publication=signal<Publication|null>(null);fix=correction();reviewId:number|null=null;decision='';
  correctionBack='catalog';
  discovery=signal<DiscoverPage|null>(null);conditions=signal<Record<string,ConditionRecord[]>>({});
  discoveryQuery='';discoveryKind='';discoveryFormat='';discoveryCategory='';
  appliedDiscovery=new URLSearchParams();
  csrf='';username='';password='';search='';category='';kind='';screenshots='';draft=empty();suggesting=false;suggestionId:number|null=null;
  heading=computed(()=>({catalog:this.user()?'Gerenciar aplicativos':'Encontre seu próximo aplicativo',discovery:'Catálogo ampliado',login:'Administração',edit:'Cadastro de aplicativo',source:'Uma fonte para descobrir mais',audit:'Histórico de alterações',checks:'Verificações',submissions:'Sugestões',correct:'Correção de ficha',publication:'Prévia da publicação'}[this.tab()]||'Catálogo'));
  published=computed(()=>this.apps().filter(a=>a.status==='published').length);
  categories=computed(()=>Array.from(new Set(this.apps().map(a=>a.category))).sort());
  constructor(){
    const params=new URLSearchParams(location.search);
    if(!location.pathname.startsWith('/admin')&&params.get('corrigir')==='1'){
      this.fix=correction(params.get('kind')||'',params.get('app')||'',params.get('name')||'',params.get('reference')||'');
      this.tab.set('correct');
      history.replaceState(null,'',location.pathname);
    }
    void this.initialize();
  }
  async request(action:string,body?:unknown):Promise<any>{const response=await fetch(this.apiUrl+'?action='+encodeURIComponent(action),{method:body===undefined?'GET':'POST',credentials:'same-origin',headers:body===undefined?{}:{'Content-Type':'application/json','X-CSRF-Token':this.csrf},body:body===undefined?undefined:JSON.stringify(body)});const value=await response.json();if(!response.ok)throw new Error(value.error||'Não foi possível concluir.');return value;}
  async run(work:()=>Promise<void>){if(this.busy())return;this.busy.set(true);this.message.set('');try{await work();}catch(e){this.message.set(e instanceof Error?e.message:'Não foi possível concluir.');}finally{this.busy.set(false);}}
  async initialize(){await this.run(async()=>{const s=await this.request('session');this.csrf=s.csrf;this.user.set(s.user);this.role.set(s.role);if(s.user&&this.tab()==='login')this.tab.set('catalog');await this.refreshApps();});if(!this.user())void this.loadConditions();}
  async refreshApps(){if(this.user()){this.apps.set((await this.request('applications')).apps);}else{const envelope=await this.request('catalog');const bytes=Uint8Array.from(atob(envelope.payload),(c)=>c.charCodeAt(0));const payload=JSON.parse(new TextDecoder().decode(bytes));const entries:Application[]=payload.apps.filter((a:Application)=>a.status==='published');
    try {const r=await fetch(new URL('../applications.json',document.baseURI));if(!r.ok)throw Error('catalog');const curated=await r.json();
    for(const a of curated.apps){entries.push({...empty(),...a,builtin:true,status:'published',url:a.source,favicon:new URL('/favicon.ico',a.source).href,description:a.description+(a.note?' '+a.note:'')});}}
    catch {this.message.set('Os programas Linux e Windows não puderam ser consultados. Os aplicativos web continuam disponíveis.');}
    this.apps.set(entries);}}
  load(){void this.run(()=>this.refreshApps());}
  openDiscovery(number:number,apply=false){
    this.tab.set('discovery');
    void this.run(async()=>{
      if(apply){this.appliedDiscovery=new URLSearchParams({q:this.discoveryQuery,platform:this.discoveryKind,format:this.discoveryFormat,category:this.discoveryCategory});}
      const query=new URLSearchParams(this.appliedDiscovery);query.set('page',String(number));
      const url=new URL('../catalogo-ampliado.php',document.baseURI);url.search=query.toString();
      const response=await fetch(url);const result=await response.json();
      if(!response.ok)throw Error(result.error||'O catálogo ampliado não está disponível.');
      this.discovery.set(result);
    });
  }
  async loadConditions(){
    try{
      const response=await fetch(new URL('../conditions.json',document.baseURI));
      if(!response.ok)return;
      const data=await response.json();const byIdentity:Record<string,ConditionRecord[]>={};
      for(const product of data.products)for(const identity of product.identities)byIdentity[identity.toLowerCase()]=product.changes;
      this.conditions.set(byIdentity);
    }catch{return;}
  }
  conditionsFor(item:CatalogResult){return this.conditions()[item.id.toLowerCase()]||[];}
  formatDate(value:string){return value.split('-').reverse().join('/');}
  filtered(){const q=this.search.toLocaleLowerCase('pt-BR');return this.apps().filter(a=>(!this.category||a.category===this.category)&&(!this.kind||(a.kind||'web')===this.kind)&&[a.name,a.description,a.category].join(' ').toLocaleLowerCase('pt-BR').includes(q));}
  installLink(app:Application){return 'linuxbr-store://app/'+(app.builtin?'builtin':'linuxbr-official')+'/'+encodeURIComponent(app.id);}
  discoveryLink(app:CatalogResult){return 'linuxbr-store://app/linuxbr-discovery/'+app.key;}
  discoveryIcon(app:CatalogResult){return new URL('/favicon.ico',app.reference).href;}
  installMessage(){this.message.set('Confirme a abertura na Loja Linux BR pelo navegador. Se o sistema não reconhecer o link, use uma versão atualizada do Linux BR ou abra o site do aplicativo. A instalação será confirmada na Loja.');}
  imageFailed(event:Event){(event.target as HTMLImageElement).style.display='none';}
  statusName(status:string){return ({draft:'Rascunho',published:this.user()?'Aprovado':'Disponível',disabled:'Desativado'} as Record<string,string>)[status]||status;}
  login(){void this.run(async()=>{const s=await this.request('login',{username:this.username,password:this.password});this.password='';this.csrf=s.csrf;this.user.set(s.user);this.role.set(s.role);await this.refreshApps();this.tab.set('catalog');});}
  logout(){void this.run(async()=>{await this.request('logout',{});this.user.set(null);this.role.set(null);const s=await this.request('session');this.csrf=s.csrf;await this.refreshApps();this.tab.set('catalog');});}
  newApp(suggest=false){this.draft=empty();this.screenshots='';this.suggesting=suggest;this.suggestionId=null;this.tab.set('edit');}
  edit(app:Application){this.draft=structuredClone(app);this.screenshots=app.screenshots.join('\n');this.suggesting=false;this.suggestionId=null;this.tab.set('edit');}
  save(){void this.run(async()=>{this.draft.screenshots=this.screenshots.split('\n').map(s=>s.trim()).filter(Boolean);this.draft.upstream_version=this.draft.upstream_version?.trim()||null;this.draft.upstream_release_url=this.draft.upstream_release_url?.trim()||null;
    if(this.suggesting){await this.request('suggest',this.draft);this.message.set('Sugestão enviada para revisão.');}else{await this.request('save',{document:this.draft,expected_revision:this.draft.revision,status:this.draft.status});if(this.suggestionId)await this.request('review-submission',{id:this.suggestionId,state:'accepted'});await this.refreshApps();this.message.set('Revisão salva. Publique o catálogo para distribuir as mudanças.');}this.tab.set('catalog');});}
  openPublication(){this.tab.set('publication');this.publication.set(null);void this.run(async()=>{this.publication.set(await this.request('preview'));});}
  groups(changes:Changes){return [{label:'Adicionados',rows:changes.added},{label:'Alterados',rows:changes.changed},{label:'Removidos da Loja',rows:changes.removed}];}
  fields(row:Difference){return Object.entries(row.fields||{}).map(([key,value])=>({key,before:this.displayValue(value.before),after:this.displayValue(value.after)}));}
  displayValue(value:unknown){return Array.isArray(value)?value.join(', '):value==null||value===''?'Sem informação':String(value);}
  fieldName(key:string){return ({name:'Nome',description:'Descrição',category:'Categoria',license:'Licença',link:'Link',url:'Página inicial',source:'Origem',favicon:'Ícone',host:'Domínio',changelog:'Notas',linux_available:'Disponibilidade para Linux',screenshots:'Capturas',upstream_version:'Versão do fornecedor',upstream_release_url:'Notas do fornecedor'} as Record<string,string>)[key]||key;}
  stateName(state:string){return ({pending:'Em análise',accepted:'Aceita',rejected:'Rejeitada'} as Record<string,string>)[state]||state;}
  publish(token:string){void this.run(async()=>{const result=await this.request('publish',{token});this.message.set('Catálogo publicado na revisão '+result.revision+'.');this.publication.set(await this.request('preview'));});}
  restore(active:number,revision:number){if(!confirm('Reativar o conteúdo desta revisão?'))return;void this.run(async()=>{const result=await this.request('restore-publication',{active,revision});this.message.set('Revisão anterior reativada na publicação '+result.revision+'.');this.publication.set(await this.request('preview'));});}
  verify(id:string){void this.run(async()=>{const result=await this.request('check',{id});this.message.set(result.available?'Site disponível. A verificação não identifica automaticamente a versão do serviço.':'Site indisponível ou limitado. Confira novamente depois.');if(this.tab()==='checks')await this.fetchChecks();});}
  sourceInfo(){this.tab.set('source');void this.run(async()=>{this.fingerprint.set((await this.request('discovery')).fingerprint);});}
  openAudit(){this.tab.set('audit');void this.run(async()=>{this.events.set((await this.request('audit')).events);});}
  async fetchChecks(){this.checks.set((await this.request('checks')).checks.map((c:any)=>({...c,result:typeof c.result==='string'?JSON.parse(c.result):c.result})));}
  openChecks(){this.tab.set('checks');void this.run(()=>this.fetchChecks());}
  openSubmissions(){this.tab.set('submissions');void this.run(async()=>{this.submissions.set((await this.request('submissions')).submissions.map((s:any)=>({...s,document:typeof s.document==='string'?JSON.parse(s.document):s.document})));});}
  reviewSuggestion(item:any){this.draft={...empty(),...item.document,status:'draft',revision:0};this.screenshots=this.draft.screenshots.join('\n');this.suggesting=false;this.suggestionId=item.id;this.tab.set('edit');}
  rejectSuggestion(item:any){void this.run(async()=>{await this.request('review-submission',{id:item.id,state:'rejected'});this.submissions.update(rows=>rows.map(row=>row.id===item.id?{...row,state:'rejected'}:row));});}
  newCorrection(app:Application){this.fix=correction(app.kind||'web',app.id,app.name,app.url);this.correctionBack='catalog';this.tab.set('correct');}
  correctDiscovery(app:CatalogResult){this.fix=correction(app.kind,app.id,app.name,app.reference);this.correctionBack='discovery';this.tab.set('correct');}
  sendCorrection(){void this.run(async()=>{const result=await this.request('correct',this.fix);this.message.set(result.message+' Protocolo '+result.id+'.');this.tab.set(this.correctionBack);});}
  decide(id:number,state:string){void this.run(async()=>{
    const result=await this.request('review-correction',{id:Number(id),state,reason:this.decision.trim()});
    this.submissions.update(rows=>rows.map(row=>row.id===id?{...row,state:result.state,document:{...row.document,history:result.history}}:row));
    this.reviewId=null;this.decision='';this.message.set('Decisão registrada. Uma alteração no catálogo exige edição e publicação.');
  });}
}
bootstrapApplication(App).catch(()=>{document.body.textContent='Não foi possível carregar o painel. Atualize a página.';});
