**Definice a formální vlastnosti.** 1‑α interval spolehlivosti pro parametr $\theta$ je náhodný interval $C_n=(a,b)$, jehož koncové body $a$ a $b$ jsou funkcemi pozorovaných dat a splňuje podmínku $P(\theta \in C_n)\ge 1-\alpha$; parametr $\theta$ je považován za pevný, zatímco interval je náhodný [kb_wasserman_ef56_page_92_0]. Tento matematický zápis odhaluje, že pravděpodobnost se vztahuje k procesu výběru vzorku, nikoli k pravděpodobnosti, že konkrétní vypočtený interval „zachytí“ pravou hodnotu.

**Interval při známém rozptylu.** Pokud je populace charakterizována známým směrodatným odchylkou $\sigma$, používá se normální rozdělení. Pro výběrový průměr $\bar X$ z $n$ nezávislých pozorování je 
$$\bar X \sim N\left(\mu,\frac{\sigma^2}{n}\right).$$
Kritická hodnota $z_{\alpha/2}$ získaná z standardní normální tabulky dává 
$$C_{\text{známý}} = \left(\bar X - z_{\alpha/2}\frac{\sigma}{\sqrt n},\; \bar X + z_{\alpha/2}\frac{\sigma}{\sqrt n}\right).$$
Tento interval je symetrický kolem $\bar X$ a jeho šířka roste s $\sigma$ a klesá s $\sqrt n$.

**Interval při neznámém rozptylu.** V praxi je $\sigma$ často neznámé; pak se nahradí výběrovou směrodatnou odchylkou $s$ a místo normálního rozdělení se použije Studentovo $t$‑rozložení se $n-1$ stupni volnosti. Kritická hodnota $t_{\alpha/2,\,n-1}$ se získá z tabulek $t$‑rozložení. Pro 95 % spolehlivost a $n=25$ je $t^*=2.064$ [kb_moore_gh78_page_356_3]. Interval má tvar
$$C_{\text{neznámý}} = \left(\bar X - t_{\alpha/2,\,n-1}\frac{s}{\sqrt n},\; \bar X + t_{\alpha/2,\,n-1}\frac{s}{\sqrt n}\right).$$
Rozdíl oproti předchozímu vzorci spočívá v širším rozdělení, což odráží dodatečnou nejistotu spojenou s odhadem $\sigma$.

**Interpretace.** Interval spolehlivosti neříká, že pravděpodobnost, že $\mu$ leží v konkrétním vypočteném intervalu, je $1-\alpha$. Správná interpretace je: pokud bychom opakovaně odebírali nezávislé vzorky stejné velikosti a pro každý vzorek konstruovali interval podle výše uvedeného postupu, přibližně $(1-\alpha)\times100\%$ těchto intervalů bude obsahovat skutečnou hodnotu $\mu$.

**Běžné mylné představy.**
1. *Pevná pravděpodobnost pro jednorázový interval.* Student často předpokládá, že po výpočtu jedné CI lze říci, že "s 95 % pravděpodobností je průměr v tomto intervalu". Toto je nesprávné, protože po výpočtu je interval již deterministický a pravděpodobnost se vztahuje k procesu tvorby intervalů, nikoli k konkrétnímu výsledku.
2. *Záměna šířky intervalu s přesností.* Šířka CI odráží nejen velikost výběru, ale také rozptyl populace a úroveň spolehlivosti. Zvýšení $1-\alpha$ (např. z 90 % na 99 %) rozšiřuje interval, i když data jsou stejná.
3. *Předpoklad, že interval zahrnuje všechny možné hodnoty parametru.* Interval je pouze segment na reálné ose; mimo něj může být pravá hodnota, ale pravděpodobnost, že se tak stane, je kontrolována úrovní $\alpha$.

**Omezení a praktické úvahy.** Vzorce předpokládají nezávislost a identicky rozdělené (i.i.d.) pozorování a normální tvar rozdělení výběrového průměru. Při výrazně nelineárních nebo silně odlehlých datech může být asymptotická aproximace neplatná a je vhodné použít robustnější metody (např. bootstrap). Dále, pokud je velikost vzorku malá ($n<30$) a rozptyl neznámý, je nutné spoléhat se na $t$‑rozložení; při větších $n$ se $t$ a $z$ hodnoty konvergují, ale stále je dobré explicitně uvést, kterou aproximaci používáme.

**Shrnutí.** Interval spolehlivosti pro průměr je nástroj, který kvantifikuje nejistotu odhadu střední hodnoty populace. Při známém $\sigma$ se používá normální kritická hodnota $z_{\alpha/2}$, při neznámém $\sigma$ se nahrazuje $s$ a využívá se $t$‑rozložení s $n-1$ stupni volnosti, jak ukazuje příklad $t^*=2.064$ pro $n=25$ a 95 % spolehlivost [kb_moore_gh78_page_356_3]. Správná interpretace a uvědomění si omezení jsou klíčové pro vyvarování se běžných mylných představ a pro správné využití CI v empirickém výzkumu.
