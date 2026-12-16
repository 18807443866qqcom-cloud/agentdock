using System;
using System.Windows;
using System.Windows.Media;
using System.Windows.Controls;
using System.Windows.Threading;
using System.Windows.Input;
using System.Windows.Media.Imaging;
using System.Windows.Media.Animation;
using System.IO;
using System.Linq;
using System.Diagnostics;
using System.Web.Script.Serialization;
using System.Text;
using Map=System.Collections.Generic.Dictionary<string,object>;

class AgentDock:Window {
    static string root=AppDomain.CurrentDomain.BaseDirectory;
    string[] ids={"codex","dsh","codebuddy","agy"},names={"Codex","DeepSeek","CodeBuddy","Antigravity"},
        colors={"#65E7C3","#7EB1FF","#BC9DFF","#8492A5"},modes={"balanced","save","strict","focus"},
        titles={"均衡","节省","禁用 Codex","攻坚"};
    Brush C(string hex){return (Brush)new BrushConverter().ConvertFromString(hex);}
    StackPanel main=new StackPanel(),rail=new StackPanel();
    TextBlock label,headline,sub,stats,log,brief;
    Border meter;
    Button pause,stop,mode,transfer;
    AgentCard[] cards=new AgentCard[4];
    TextBlock[] dots=new TextBlock[4];
    Map data;
    TextBox termBox; Button[] termTabs=new Button[3]; int termSel=0; string termCache="";
    Grid flowHost; Border flowBar; TranslateTransform flowT; Storyboard flowSb; bool flowHot,flowInit;
    string folder,nonce;
    bool running,compact;
    int selection;
    TextBlock T(string s,double size,string color="#EDF4FF"){
        return new TextBlock{Text=s,FontSize=size,Foreground=C(color),TextTrimming=TextTrimming.CharacterEllipsis,VerticalAlignment=VerticalAlignment.Center};
    }
    Button B(string title, Action act){
        var b=new Button{Content=title,Height=29,Padding=new Thickness(8,0,8,0),Margin=new Thickness(2),FontSize=12,
            Cursor=Cursors.Hand,Foreground=C("#E6E9FF"),Background=C("#243353"),BorderThickness=new Thickness(0)};
        var frame=new FrameworkElementFactory(typeof(Border));
        frame.SetValue(Border.CornerRadiusProperty,new CornerRadius(7));
        frame.SetValue(Border.BackgroundProperty,b.Background);
        frame.SetValue(Border.PaddingProperty,new Thickness(8,0,8,0));
        var presenter=new FrameworkElementFactory(typeof(ContentPresenter));
        presenter.SetValue(FrameworkElement.VerticalAlignmentProperty,VerticalAlignment.Center);
        presenter.SetValue(FrameworkElement.HorizontalAlignmentProperty,HorizontalAlignment.Center);
        frame.AppendChild(presenter);
        b.Template=new ControlTemplate(typeof(Button)){VisualTree=frame};
        b.IsEnabledChanged+=(s,e)=>b.Opacity=b.IsEnabled?1:.48;
        b.MouseEnter+=(s,e)=>b.Foreground=C("#F0D4FF");
        b.MouseLeave+=(s,e)=>b.Foreground=C("#E6E9FF");
        b.Click+=(s,e)=>act();
        return b;
    }
    StackPanel Row(){return new StackPanel{Orientation=Orientation.Horizontal,Margin=new Thickness(0,4,0,0)};}
    void Resize(bool small){
        compact=small;
        var w=SystemParameters.WorkArea;
        Height=Math.Min(w.Height-16,small?234:900); Width=small?56:380;
        Left=w.Right-Width-8;Top=w.Top+(w.Height-Height)/2;
        main.Visibility=small?Visibility.Collapsed:Visibility.Visible;
        rail.Visibility=small?Visibility.Visible:Visibility.Collapsed;
    }
    void Menu(Button b,string[] values,Action<int> choose){
        var menu=new ContextMenu();
        for(int i=0;i<values.Length;i++){
            int idx=i;
            var mi=new MenuItem{Header=values[i]};mi.Click+=(s,e)=>choose(idx);menu.Items.Add(mi);
        }
        menu.PlacementTarget=b;menu.IsOpen=true;
    }
    void Send(string cmd){
        if(!running)return;
        var d=Path.Combine(folder,"cmd-"+nonce);
        if(!Directory.Exists(d))return;
        string file=Path.Combine(d,DateTime.UtcNow.Ticks.ToString());
        File.WriteAllText(file,cmd);
        File.Move(file,file+".cmd");
    }
    void Assign(){
        string[] jobs=((System.Collections.IEnumerable)data["waiting"]).Cast<string>().ToArray();
        if(jobs.Length==0){MessageBox.Show("目前没有尚未派发的模型任务。");return;}
        string key=nonce;
        Menu(transfer,jobs,i=>Menu(transfer,names.Take(3).ToArray(),j=>{
            if(key==nonce && running)Send("assign "+jobs[i]+" "+ids[j]);
        }));
    }
    void Replay(){
        if(running)return;
        var p=new ProcessStartInfo(Path.Combine(root,@".venv-ag2\Scripts\python.exe"),"-X utf8 orchestrator.py --ag2");
        p.UseShellExecute=false;p.CreateNoWindow=true;p.WorkingDirectory=root;
        p.EnvironmentVariables["DOCK_DEMO"]="1";Process.Start(p);
    }
    void Open(string f){Process.Start("explorer.exe","\""+f+"\"");}
    public AgentDock(){
        Title="AgentDock";Topmost=true;WindowStyle=WindowStyle.None;ResizeMode=ResizeMode.NoResize;
        var bg=new LinearGradientBrush{StartPoint=new Point(0,0),EndPoint=new Point(1,1)};
        bg.GradientStops.Add(new GradientStop((Color)ColorConverter.ConvertFromString("#0A1020"),0));
        bg.GradientStops.Add(new GradientStop((Color)ColorConverter.ConvertFromString("#101A31"),0.55));
        bg.GradientStops.Add(new GradientStop((Color)ColorConverter.ConvertFromString("#1C1231"),1));
        Background=bg;FontFamily=new FontFamily("Microsoft YaHei UI");UseLayoutRounding=true;
        var grid=new Grid{Background=Background};Content=grid;
        var scroll=new ScrollViewer{Content=main,VerticalScrollBarVisibility=ScrollBarVisibility.Auto,HorizontalScrollBarVisibility=ScrollBarVisibility.Disabled};
        grid.Children.Add(scroll);grid.Children.Add(rail);
        main.Margin=new Thickness(14,8,14,8);
        flowT=new TranslateTransform(-360,0);
        flowBar=new Border{Width=720,Height=3,HorizontalAlignment=HorizontalAlignment.Left,RenderTransform=flowT,IsHitTestVisible=false};
        var fb=new LinearGradientBrush{StartPoint=new Point(0,0),EndPoint=new Point(1,0)};
        fb.GradientStops.Add(new GradientStop((Color)ColorConverter.ConvertFromString("#6366F1"),0));
        fb.GradientStops.Add(new GradientStop((Color)ColorConverter.ConvertFromString("#7C3AED"),0.34));
        fb.GradientStops.Add(new GradientStop((Color)ColorConverter.ConvertFromString("#EC4899"),0.5));
        fb.GradientStops.Add(new GradientStop((Color)ColorConverter.ConvertFromString("#7C3AED"),0.66));
        fb.GradientStops.Add(new GradientStop((Color)ColorConverter.ConvertFromString("#6366F1"),1));
        flowBar.Background=fb;flowBar.Opacity=0.5;
        flowHost=new Grid{Height=3,ClipToBounds=true,Margin=new Thickness(0,0,0,4)};
        flowHost.Children.Add(flowBar);
        main.Children.Add(flowHost);
        var top=Row();main.Children.Add(top);
        var brand=T("◆  AgentDock",19,"#C4B5FD");brand.FontWeight=FontWeights.Bold;brand.Width=158;
        var bb=new LinearGradientBrush{StartPoint=new Point(0,0),EndPoint=new Point(1,0)};
        bb.GradientStops.Add(new GradientStop((Color)ColorConverter.ConvertFromString("#C4B5FD"),0));
        bb.GradientStops.Add(new GradientStop((Color)ColorConverter.ConvertFromString("#F0ABFC"),0.55));
        bb.GradientStops.Add(new GradientStop((Color)ColorConverter.ConvertFromString("#FDA4AF"),1));
        brand.Foreground=bb;
        top.Children.Add(brand);
        top.Children.Add(B("置顶",()=>{Topmost=!Topmost;((Button)top.Children[1]).Content=Topmost?"置顶":"浮动";}));
        top.Children.Add(B("折叠",()=>Resize(true)));top.Children.Add(B("×",Close));
        label=T("等待任务",11,"#93E9D8"); label.Margin=new Thickness(2,10,0,3);main.Children.Add(label);
        headline=T("本地工作流",16.5,"#F8FAFF");headline.FontWeight=FontWeights.SemiBold; main.Children.Add(headline);
        sub=T("",12,"#A9BBD6");main.Children.Add(sub);
        var mg=new LinearGradientBrush{StartPoint=new Point(0,0),EndPoint=new Point(1,0)};
        mg.GradientStops.Add(new GradientStop((Color)ColorConverter.ConvertFromString("#6366F1"),0));
        mg.GradientStops.Add(new GradientStop((Color)ColorConverter.ConvertFromString("#7C3AED"),0.55));
        mg.GradientStops.Add(new GradientStop((Color)ColorConverter.ConvertFromString("#EC4899"),1));
        meter=new Border{Background=mg,HorizontalAlignment=HorizontalAlignment.Left,CornerRadius=new CornerRadius(3),Width=0};
        var track=new Border{Background=C("#1E2C46"),Height=6,Margin=new Thickness(0,9,0,7),CornerRadius=new CornerRadius(3),Child=meter};
        main.Children.Add(track);
        rail.Children.Add(B("‹",()=>Resize(false)));
        for(int i=0;i<4;i++){
            cards[i]=new AgentCard(names[i],colors[i]){Margin=new Thickness(0,6,0,0)};
            main.Children.Add(cards[i]);
            dots[i]=T(new[]{"GPT","DSH","CBC","AGY"}[i],12,colors[i]);
            dots[i].Height=36; dots[i].TextAlignment=TextAlignment.Center;rail.Children.Add(dots[i]);
        }
        brief=T("",12);brief.TextAlignment=TextAlignment.Center;rail.Children.Add(brief);
        stats=T("",13,"#9FF0E0");stats.Margin=new Thickness(0,11,0,7);main.Children.Add(stats);
        log=T("",11,"#B1C2D8"); log.Height=91;log.LineHeight=17;log.LineStackingStrategy=LineStackingStrategy.BlockLineHeight;main.Children.Add(log);
        var termHead=Row(); main.Children.Add(termHead);
        var termLabel=T("实时终端",11,"#A9BBD6"); termLabel.Margin=new Thickness(0,5,6,0); termHead.Children.Add(termLabel);
        string[] termNames={"DSH","CodeBuddy","Codex"};
        for(int i=0;i<3;i++){
            int idx=i;
            termTabs[i]=B(termNames[i],()=>{termSel=idx;termCache="";UpdateView();});
            termTabs[i].ToolTip="查看该 Agent 子进程的实时 stdout / stderr（只读）";
            termHead.Children.Add(termTabs[i]);
        }
        termBox=new TextBox{IsReadOnly=true,AcceptsReturn=true,TextWrapping=TextWrapping.NoWrap,Height=128,MaxLength=200000,
            Background=C("#070C17"),Foreground=C("#C9D5E6"),BorderBrush=C("#263A5A"),BorderThickness=new Thickness(1),
            FontFamily=new FontFamily("Consolas"),FontSize=11,Padding=new Thickness(7,4,7,4),
            VerticalScrollBarVisibility=ScrollBarVisibility.Auto,HorizontalScrollBarVisibility=ScrollBarVisibility.Auto,
            Text="等待受管调用…"};
        main.Children.Add(termBox);
        string modefile=Path.Combine(root,"dock-mode.txt");
        if(File.Exists(modefile))selection=Math.Max(0,Array.IndexOf(modes,File.ReadAllText(modefile).Trim()));
        var ctrl=Row(); main.Children.Add(ctrl);
        mode=B("策略 · "+titles[selection],()=>Menu(mode,titles,i=>{
            selection=i;File.WriteAllText(modefile,modes[i]);mode.Content="策略 · "+titles[i];
        }));
        mode.ToolTip="只影响尚未派发的在线任务，禁用 Codex 时专属任务可能无法执行";
        ctrl.Children.Add(mode);
        pause=B("暂停",()=>Send((bool)data["paused"]?"resume":"pause"));ctrl.Children.Add(pause);
        transfer=B("转派",Assign);ctrl.Children.Add(transfer);
        stop=B("终止",()=>{if(MessageBox.Show("终止本轮受管任务？已产生的用量不会返还。","AgentDock",MessageBoxButton.YesNo)==MessageBoxResult.Yes)Send("stop");});
        ctrl.Children.Add(stop);
        var foot=Row();main.Children.Add(foot);
        foot.Children.Add(B("离线演示",Replay));foot.Children.Add(B("运行记录",()=>Open(folder??Path.Combine(root,"runs"))));
        foot.Children.Add(B("配置目录",()=>Open(root)));
        var tip=T("仅显示受管任务   ·   用量在回执到达后更新",11,"#8295B0");tip.Margin=new Thickness(2,8,0,0);main.Children.Add(tip);
        Resize(false);
        var timer=new DispatcherTimer{Interval=TimeSpan.FromMilliseconds(500)};
        timer.Tick+=(s,e)=>UpdateView();timer.Start();Loaded+=(s,e)=>UpdateView();
        KeyDown+=(s,e)=>{if(e.Key==Key.Escape)Resize(!compact);};
    }
    static string ReadTail(string path,int max){
        try{
            if(!File.Exists(path))return "";
            using(var fs=new FileStream(path,FileMode.Open,FileAccess.Read,FileShare.ReadWrite|FileShare.Delete)){
                long len=fs.Length; if(len>max)fs.Seek(len-max,SeekOrigin.Begin);
                using(var rd=new StreamReader(fs,Encoding.UTF8))return rd.ReadToEnd();
            }
        }catch(Exception){return "";}
    }
    void UpdateTerminal(string runDir,bool runningTask){
        try{
            string[] aids={"dsh","codebuddy","codex"};
            string[] tcol={"#7EB1FF","#BC9DFF","#65E7C3"};
            for(int i=0;i<3;i++){if(termTabs[i]!=null)termTabs[i].Foreground=C(i==termSel?tcol[i]:"#7C8CA2");}
            if(termBox==null||string.IsNullOrEmpty(runDir))return;
            string id=aids[termSel];
            string key=runDir+"|"+termSel+"|";
            string body="";
            string best="",bestStarted="";
            if(id=="codex"){
                key+="codex";
                body="按当前策略 allow_codex = false、max_codex_calls = 0\n网关在进程启动前硬拦截，不会启动任何 Codex 进程。";
            }else{
                string logroot=Path.Combine(runDir,"logs");
                string metaRaw=""; Map bestMeta=null;
                if(Directory.Exists(logroot)){
                    foreach(var sub in Directory.GetDirectories(logroot)){
                        string mf=Path.Combine(sub,"live.json");
                        if(!File.Exists(mf))continue;
                        Map m=null; string raw="";
                        try{raw=File.ReadAllText(mf);m=new JavaScriptSerializer().Deserialize<Map>(raw);}catch(Exception){}
                        if(m==null||S(m,"agent")!=id)continue;
                        string started=S(m,"started");
                        if(best.Length==0||string.CompareOrdinal(started,bestStarted)>=0){best=sub;bestStarted=started;metaRaw=raw;bestMeta=m;}
                    }
                }
                if(best.Length==0){
                    key+="none";
                    body=(id=="dsh"?"本次运行未调用 DeepSeek DSH（尚无 live 记录）。":"本次运行未调用 CodeBuddy（尚无 live 记录）。");
                }else{
                    Map m=bestMeta;
                    string status=S(m,"status","?");string pid=S(m,"pid","");string task=S(m,"task","");string kind=S(m,"kind","");
                    bool ok=(Has(m,"ok")&&Convert.ToBoolean(m["ok"]))||(kind=="candidate"&&status=="done");
                    string st;
                    if(status=="running"){
                        st="运行中 · PID "+pid+" · "+task;
                        DateTimeOffset t0;
                        if(DateTimeOffset.TryParse(S(m,"started",""),out t0)){
                            double sec=(DateTimeOffset.Now-t0).TotalSeconds;if(sec<0)sec=0;
                            st+=" · "+sec.ToString("0.0")+"s";
                        }
                    }else{
                        st="已结束 · "+task+" · "+(ok?"通过":("失败/"+(kind.Length>0?kind:"unknown")));
                        string secs=S(m,"seconds","");
                        if(secs.Length>0)st+=" · "+secs+"s";
                    }
                    key+=best+"|"+st;
                    body="$ "+S(m,"cmd","")+"\n["+st+"]\n";
                    string o=ReadTail(Path.Combine(best,"live.text.txt"),9000);
                    if(o.Trim().Length==0)o=ReadTail(Path.Combine(best,"live.stdout.txt"),9000);
                    string e=ReadTail(Path.Combine(best,"live.stderr.txt"),2500);
                    body+=o;
                    if(e.Trim().Length>0)body+=(o.Length>0&&!o.EndsWith("\n")?"\n":"")+"[stderr]\n"+e;
                    if(o.Length==0&&e.Length==0)body+="…等待子进程输出…";
                }
            }
            if(key==termCache)return;
            termCache=key;
            termBox.Text=body;
            if(id!="codex"&&bestStarted.Length>0&&body.IndexOf("运行中")>=0)termBox.ScrollToEnd();
        }catch(Exception ex){
            try{if(termBox!=null)termBox.Text="终端读取失败: "+ex.Message;}catch(Exception){}
        }
    }
    void UpdateFlow(bool hot){
        if(flowInit&&hot==flowHot)return;
        flowInit=true;flowHot=hot;
        try{if(flowSb!=null)flowSb.Stop(this);}catch(Exception){}
        flowSb=null;
        bool motion=true;try{motion=SystemParameters.ClientAreaAnimation;}catch(Exception){}
        if(!motion){flowBar.Opacity=hot?1.0:0.55;flowT.X=-320;return;}
        var sb=new Storyboard();
        var xa=new DoubleAnimation(-360,0,TimeSpan.FromSeconds(hot?1.25:7.0)){RepeatBehavior=RepeatBehavior.Forever};
        Storyboard.SetTarget(xa,flowT);Storyboard.SetTargetProperty(xa,new PropertyPath("X"));sb.Children.Add(xa);
        var oa=new DoubleAnimation(hot?0.85:0.42,hot?1.0:0.68,TimeSpan.FromSeconds(hot?0.8:3.0)){AutoReverse=true,RepeatBehavior=RepeatBehavior.Forever};
        Storyboard.SetTarget(oa,flowBar);Storyboard.SetTargetProperty(oa,new PropertyPath("Opacity"));sb.Children.Add(oa);
        flowSb=sb;sb.Begin(this,true);
    }
    static string Num(long n){return n.ToString("N0");}
    static bool Has(Map m,string k){return m!=null&&m.ContainsKey(k)&&m[k]!=null;}
    static string S(Map m,string k,string dv=""){
        try{if(!Has(m,k))return dv;return Convert.ToString(m[k]);}catch(Exception){return dv;}
    }
    static long L(Map m,string k){
        try{if(!Has(m,k))return 0;return Convert.ToInt64(m[k]);}catch(Exception){return 0;}
    }
    void UpdateView(){
      try{
        var file=Directory.GetDirectories(Path.Combine(root,"runs")).Select(d=>new FileInfo(Path.Combine(d,"dock.json")))
             .Where(f=>f.Exists).OrderByDescending(f=>f.LastWriteTimeUtc).FirstOrDefault();
        if(file==null){pause.IsEnabled=transfer.IsEnabled=stop.IsEnabled=false;return;}
        string content;
        using(var f=new FileStream(file.FullName,FileMode.Open,FileAccess.Read,FileShare.ReadWrite|FileShare.Delete))
        using(var reader=new StreamReader(f))content=reader.ReadToEnd();
        data=new JavaScriptSerializer().Deserialize<Map>(content);
        folder=file.DirectoryName;nonce=(string)data["nonce"];
        bool final=(bool)data["final"], demo=(bool)data["offline"],paused=(bool)data["paused"];
        running=!final && (DateTime.UtcNow-file.LastWriteTimeUtc).TotalSeconds<5;
        pause.IsEnabled=stop.IsEnabled=running;transfer.IsEnabled=running&&!demo;
        pause.Content=paused?"继续":"暂停";
        int done=(int)data["done"], total=(int)data["total"];
        label.Text=(demo?"离线回放  /  历史用量":"在线任务  /  "+data["mode"])+"      "+((bool)data["stopped"]?"已终止":final?(done==total?"全部通过":"存在失败"):!running?"连接中断":paused?"暂停派单":"运行中");
        headline.Text=(string)data["title"];
        brief.Text=done+"/"+total;
        var active=(Map)data["cards"];
        sub.Text=done+" / "+total+" 项完成     ·     "+(running?active.Count:0)+" 项执行中";
        meter.Width=Math.Max(0,((Border)meter.Parent).ActualWidth*done/total);
        long sum=0,cache=0;int missing=0;
        var activeMap=data.ContainsKey("cards")&&data["cards"] is Map?(Map)data["cards"]:new Map();
        UpdateFlow(running&&activeMap.Count>0);
        for(int i=0;i<4;i++){
            string id=ids[i];
            try{
                var rows=((System.Collections.IEnumerable)data["rows"]).Cast<Map>().Where(r=>S(r,"agent")==id).ToArray();
                long tok=0;bool known=true;
                foreach(var r in rows){
                    if(!Has(r,"input")||!Has(r,"output")){missing++;known=false;continue;}
                    tok+=L(r,"input")+L(r,"output");cache+=L(r,"cached");
                }
                sum+=tok;
                string detail=new[]{"GPT  ·  Medium","DeepSeek Flash","DeepSeek V4.1 Flash","Gemini  ·  未接入本轮路由"}[i];
                string status=i==3?"停用":"空闲",info="尚无本轮回执";
                bool busy=running&&activeMap.ContainsKey(id);
                string model=detail;
                if(rows.Length>0){
                    Map last=rows.Last();
                    string task=S(last,"task",S(last,"job","任务"));
                    string kind=S(last,"kind","unknown");
                    string md=S(last,"model",""),ef=S(last,"effort","");
                    string modelEff=(md.Length>0?md:model)+(ef.Length>0?" / "+ef:"");
                    detail=task+"  ·  "+modelEff;
                    bool ok=false;try{ok=last.ContainsKey("ok")&&Convert.ToBoolean(last["ok"]);}catch(Exception){}
                    status=ok?"通过":"失败 · "+kind;
                    info=(known?Num(tok):"—")+" Token   ·   "+S(last,"seconds","0")+" s   ·   "+rows.Length+" 次";
                }
                if(busy){
                    var c=activeMap[id] as Map;
                    if(c!=null){
                        string pidv=S(c,"pid","0");
                        status=demo?"回放中":(pidv!="0"?"工作中":"调度中");
                        detail=S(c,"job","")+"  ·  "+S(c,"detail","");
                        info=demo?"使用历史回执":(pidv!="0"?model+" · PID "+pidv+"   ·   "+S(c,"seconds","0")+" s":"等待进程或验收");
                    }
                }
                cards[i].Refresh(status,detail,info,busy);cards[i].ToolTip=detail;
                dots[i].Opacity=busy?1:.45;
            }catch(Exception ex){label.ToolTip=ex.Message;cards[i].ToolTip=ex.Message;}
        }
        int rowCount=0;try{rowCount=((System.Collections.IEnumerable)data["rows"]).Cast<Map>().Count();}catch(Exception){}
        stats.Text=running&&rowCount==0?"等待客户端返回用量":Num(sum)+" Token    ·    已缓存 "+Num(cache)+(missing>0?"    "+missing+" 次未知":"");
        log.Text=String.Join("\n",((System.Collections.IEnumerable)data["log"]).Cast<string>().Reverse().Take(5)).Replace("running","已派单").Replace("done","通过").Replace("blocked","阻塞").Replace("failed","失败");
        UpdateTerminal(Path.GetDirectoryName(file.FullName),running);
      }catch(Exception ex){label.Text="状态读取中";label.ToolTip=ex.Message;}
    }
    [STAThread] public static void Main(string[] args){
        var app=new Application();var w=new AgentDock();
        if(args.Contains("--check")){
            w.UpdateView(); var v=(Grid)w.Content;w.Content=null;v.Measure(new Size(w.Width,w.Height));v.Arrange(new Rect(0,0,w.Width,w.Height));v.UpdateLayout();w.UpdateView();v.UpdateLayout();
            if(w.label.Text=="状态读取中"||w.data==null||String.IsNullOrEmpty(w.stats.Text)){File.WriteAllText(Path.Combine(root,"check.txt"),w.label.Text+" "+w.label.ToolTip); Environment.Exit(2);}
            var img=new RenderTargetBitmap((int)w.Width,(int)w.Height,96,96,PixelFormats.Pbgra32);
            img.Render(v);var png=new PngBitmapEncoder();png.Frames.Add(BitmapFrame.Create(img));
            using(var s=File.Create(Path.Combine(root,"AgentDock.png")))png.Save(s);
            return;
        }
        app.Run(w);
    }
}
