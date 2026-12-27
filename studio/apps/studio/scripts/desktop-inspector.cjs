const connectMain = async () => {
  const targets = await (await fetch('http://127.0.0.1:9229/json')).json();
  const ws = new WebSocket(targets[0].webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { ws.addEventListener('open', resolve, {once:true}); ws.addEventListener('error', reject, {once:true}); });
  let id=0;
  return { close:()=>ws.close(), evaluate:expression=>new Promise((resolve,reject)=>{
    const request=++id;
    const timeout=setTimeout(()=>{ws.removeEventListener('message',listener);reject(Error('Main inspector timed out'));},15000);
    const listener=event=>{const data=JSON.parse(event.data);if(data.id!==request)return;
      clearTimeout(timeout);ws.removeEventListener('message',listener);
      if(data.result?.exceptionDetails)reject(Error(JSON.stringify(data.result.exceptionDetails)));else resolve(data.result?.result?.value);};
    ws.addEventListener('message',listener);
    ws.send(JSON.stringify({id:request,method:'Runtime.evaluate',params:{expression,returnByValue:true,awaitPromise:true}}));
  })};
};
module.exports={connectMain};
