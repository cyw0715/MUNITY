const fs=require('node:fs'),path=require('node:path')
const base=path.join(__dirname,'../frontend')
const local=require('node:module').createRequire(path.join(base,'package.json'))
const sfc=local('vue/compiler-sfc'),parser=local('@babel/parser')
let js=0,vue=0
for (let rel of ['vite.config.js', ...fs.readdirSync(path.join(base,'src'),{recursive:true}).map(s=>'src/'+s)]) {
  if(!/\.(js|vue)$/.test(rel))continue
  let file=path.join(base,rel),source=fs.readFileSync(file,'utf8')
  if(rel.endsWith('.js')){parser.parse(source,{sourceType:'module'});js++;continue}
  const {descriptor,errors}=sfc.parse(source,{filename:file})
  if(errors.length)throw Error(file+': '+errors)
  if(descriptor.script||descriptor.scriptSetup)sfc.compileScript(descriptor,{id:'audit'})
  if(descriptor.template){
    const result=sfc.compileTemplate({source:descriptor.template.content,id:'audit',filename:file})
    if(result.errors.length)throw Error(file+': '+result.errors)
  }
  vue++
}
console.log({vue,js})
