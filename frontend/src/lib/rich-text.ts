export type Inline={kind:"text"|"strong"|"em"|"link";text:string;href?:string};
export function safeLink(value:string){
  if(/[\u0000-\u0020]|%0[ad]/i.test(value))return null;
  try{const url=new URL(value);return ["https:","mailto:"].includes(url.protocol)&&!url.username&&!url.password?url.href:null;}catch{return null;}
}
export function inline(value:string):Inline[]{
  const pattern=/(\*\*[^*\n]+\*\*|\*[^*\n]+\*|\[[^\]\n]{1,200}\]\((?:https:\/\/|mailto:)[^)\s]{1,1500}\)|https:\/\/[^\s<>]+|mailto:[^\s<>]+)/g;
  const result:Inline[]=[];let position=0;
  for(const match of value.matchAll(pattern)){
    if(match.index!>position)result.push({kind:"text",text:value.slice(position,match.index)});
    const token=match[0];
    if(token.startsWith("**"))result.push({kind:"strong",text:token.slice(2,-2)});
    else if(token.startsWith("*"))result.push({kind:"em",text:token.slice(1,-1)});
    else{
      const link=token.match(/^\[([^\]]+)\]\(([^)]+)\)$/),text=link?.[1]??token,href=safeLink(link?.[2]??token);
      result.push(href?{kind:"link",text,href}:{kind:"text",text:token});
    }
    position=match.index!+token.length;
  }
  if(position<value.length)result.push({kind:"text",text:value.slice(position)});return result;
}
