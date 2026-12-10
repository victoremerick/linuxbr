import fs from 'node:fs';
import {gunzipSync,gzipSync} from 'node:zlib';
const source=new URL('../../../packages/linuxbr-system/files/usr/share/linuxbr/store/catalog.json',import.meta.url);
const catalog=JSON.parse(fs.readFileSync(source,'utf8'));
const value={reviewed:catalog.reviewed,apps:catalog.apps.map(({id,name,kind,category,description,source,note})=>({id,name,kind,category,description,source,note}))};
fs.writeFileSync(new URL('../public/applications.json',import.meta.url),JSON.stringify(value,null,2)+'\n');
console.log('Catálogo público preparado: '+value.apps.length+' programas.');

const base = JSON.parse(gunzipSync(fs.readFileSync(new URL('discovery.json.gz',source))));
const expansionFile = new URL('discovery-expansion.json.gz',source);
const expansion = fs.existsSync(expansionFile) ? JSON.parse(gunzipSync(fs.readFileSync(expansionFile))) : [];
const discovery = [...base,...expansion];
const unique = new Set();
for (const row of discovery) {
  if (!Array.isArray(row)||row.length!==6||!row.every(field=>typeof field==='string'))
    throw Error('Entrada inválida no catálogo ampliado.');
  const key = row.slice(0,3).join('\0').toLowerCase();
  if (unique.has(key)) throw Error('Entrada repetida no catálogo ampliado.');
  unique.add(key);
}
fs.writeFileSync(new URL('../public/catalogo-ampliado.json.gz',import.meta.url),gzipSync(JSON.stringify(discovery),{level:9}));
fs.copyFileSync(new URL('conditions.json',source),new URL('../public/conditions.json',import.meta.url));
console.log('Catálogo ampliado preparado: '+discovery.length+' fichas, '+expansion.length+' novas.');
