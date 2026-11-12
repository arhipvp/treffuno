import { inline } from "@/lib/rich-text";
function line(value:string){return inline(value).map((part,index)=>part.kind==="strong"?<strong key={index}>{part.text}</strong>:part.kind==="em"?<em key={index}>{part.text}</em>:part.kind==="link"?<a key={index} href={part.href} target="_blank" rel="noopener noreferrer">{part.text}</a>:part.text);}
export default function RichText({body}:{body:string}){
  const groups:{kind:"p"|"ul"|"ol";lines:string[]}[]=[];
  for(const text of body.split("\n")){
    const unordered=text.match(/^[-*]\s+(.+)$/),ordered=text.match(/^\d+\.\s+(.+)$/),kind=unordered?"ul":ordered?"ol":"p",value=unordered?.[1]??ordered?.[1]??text;
    const last=groups.at(-1);if(kind!=="p"&&last?.kind===kind)last.lines.push(value);else groups.push({kind,lines:[value]});
  }
  return <div className="rich-text">{groups.map((group,index)=>group.kind==="p"?<p key={index}>{group.lines[0]?line(group.lines[0]):<br/>}</p>:group.kind==="ul"?<ul key={index}>{group.lines.map((text,i)=><li key={i}>{line(text)}</li>)}</ul>:<ol key={index}>{group.lines.map((text,i)=><li key={i}>{line(text)}</li>)}</ol>)}</div>;
}
