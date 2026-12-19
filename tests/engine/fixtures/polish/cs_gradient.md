**Základní princip gradientního sestupu.** Většina úloh strojového učení lze formulovat jako minimalizaci skalární ztrátové funkce $f:\mathbb{R}^d\rightarrow\mathbb{R}$, která měří, jak dobře model odpovídá tréninkovým datům. Gradientní sestup (gradient descent) iterativně aktualizuje parametr $x$ podle pravidla

$$
 x^{(t+1)} = x^{(t)} - \varepsilon \nabla f\bigl(x^{(t)}\bigr),
$$

kde $\varepsilon>0$ je učební rychlost a $\nabla f(x^{(t)})$ je gradient ztrátové funkce v bodě $x^{(t)}$ [kb_goodfellow_kl12_page_80_1]. Tento krok představuje pohyb v protisměru směru nejstrmějšího růstu, čímž se očekává pokles hodnoty $f$.

**Role učební rychlosti.** Hodnota $\varepsilon$ určuje velikost kroku. Příliš velká učební rychlost může způsobit, že iterace přeskočí oblast minima a dokonce diverguje, zatímco příliš malá vede k velmi pomalému konvergenci a vysoké výpočetní náročnosti. Prakticky se volí $\varepsilon$ tak, aby splňovala podmínky spojené s Lipschitzovskou konstantou gradientu $L$: $0<\varepsilon<2/L$ zaručuje, že sekvence $\{x^{(t)}\}$ bude klesat v hodnotě $f$.

**Záruka konvergence pro konvexní funkce.** Pokud je $f$ konvexní a má Lipschitzovský gradient, pak každá posloupnost generovaná gradientním sestupem s vhodně zvolenou konstantní učební rychlostí konverguje k globálnímu minimu $x^* = \arg\min_x f(x)$. Navíc lze dokázat, že rozdíl $f(x^{(t)})-f(x^*)$ klesá alespoň lineárně, pokud je $f$ silně konvexní, a podlineárně v obecně konvexním případě. Tyto teoretické výsledky poskytují formální oporu praktickému používání gradientního sestupu v široké škále modelů.

**Stochastický gradientní sestup (SGD).** V reálných aplikacích je výpočet celého gradientu $\nabla f$ často příliš nákladný, protože vyžaduje projít celé tréninkové množství. Stochastické gradientní metody používají nestrukturovaný, ale nesystematický odhad gradientu založený na jedné ukázce nebo malém mini‑batchi. Formálně lze zápis SGD vyjádřit jako

$$
 x^{(t+1)} = x^{(t)} - a_t \hat{g}_t,
$$

kde $\hat{g}_t$ je nepředpojatý odhad $\nabla f(x^{(t)})$ a $a_t$ je časově proměnná učební rychlost. Pokud je zvolena takzvaná *diminishing step size* splňující podmínky $\sum_{k=1}^{\infty} a_k = \infty$ a $\sum_{k=1}^{\infty} a_k^{2} < \infty$, pak SGD konverguje v očekávání k optimu pro silně konvexní cíle s podlineární rychlostí $O(1/k)$ [kb_bottou_mn34_page_5_0].

**Mini‑batchová varianta.** Prakticky se často používá mini‑batch SGD, kde se gradient odhaduje na skupině $B$ příkladů (např. $|B|=32$). Tento přístup snižuje varianci odhadu $\hat{g}_t$ oproti čistě jednopříkladové verzi, což vede k plynulejšímu spádovému chování a lepší využitelnosti moderních paralelních hardwarových architektur (GPU). Navíc umožňuje efektivnější využití lineárních algebraických operací, jako jsou maticové násobení, což urychluje výpočetní čas.

**Praktické úvahy o volbě učební rychlosti.** V praxi se učební rychlost často mění během tréninku pomocí harmonogramů (např. exponenciální útlum, step decay) nebo adaptivních metod (Adam, RMSProp), které automaticky upravují $\varepsilon$ pro každý parametr. Přesto je důležité mít na paměti teoretické podmínky: pokud se učební rychlost snižuje příliš rychle, může dojít k předčasnému „zaseknutí“ v blízkosti podoptimálního bodu; pokud se snižuje příliš pomalu, trénink může být neefektivní. Proto se doporučuje kombinovat počáteční experimenty s grid search nebo bayesovským optimalizačním postupem a následně sledovat průběh ztráty, aby bylo možné včas upravit učební plán.

**Shrnutí.** Gradientní sestup poskytuje jednoduchý a univerzální mechanismus pro minimalizaci ztrátových funkcí, přičemž klíčovým parametrem je učební rychlost, jejíž správná volba zajišťuje stabilní a rychlou konvergenci. Pro velké datové sady jsou nezbytné stochastické a mini‑batchové varianty, které zachovávají konvergenční vlastnosti za podmínek na sekvenci krokových koeficientů, jak dokládá teorie stochastických gradientních metod [kb_bottou_mn34_page_5_0].
