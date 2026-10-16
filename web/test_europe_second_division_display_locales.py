"""Second-division Central European and Nordic club-name localization.

UI-only dictionary, no Team ID or provider identity creation. Extends PR #63.
"""
from django.test import SimpleTestCase
from web.templatetags.entity_names import localize_entity_name

EXPECTED = {
    "1. SK Prostějov": ("Простейов", "Простейов"),
    "FC Baník Ostrava B": ("Баник Острава Б", "Банік Острава Б"),
    "FC Sellier & Bellot Vlašim": ("Влашим", "Влашим"),
    "FC SILON Táborsko": ("Таборско", "Таборсько"),
    "FK Arsenal Česká Lípa": ("Арсенал Ческа-Липа", "Арсенал Чеська-Липа"),
    "FK Třinec": ("Тршинец", "Тржинець"),
    "Fotbal Příbram": ("Пршибрам", "Пржибрам"),
    "SK Hanácká Slavia Kroměříž": ("Ганацка Славия Кромержиж", "Ганацька Славія Кромержиж"),
    "SK Kladno": ("Кладно", "Кладно"),
    "SK Slavia Praha B": ("Славия Прага Б", "Славія Прага Б"),
    "MŠK Považská Bystrica": ("Поважска-Бистрица", "Поважська-Бистриця"),
    "FK Pohronie": ("Погронье", "Погроньє"),
    "MŠK Žilina B": ("Жилина Б", "Жиліна Б"),
    "FK Inter Bratislava": ("Интер Братислава", "Інтер Братислава"),
    "FC Slovan Galanta": ("Слован Галанта", "Слован Галанта"),
    "OFK Baník Lehota pod Vtáčnikom": ("Баник Легота-под-Втачником", "Банік Легота-под-Втачніком"),
    "ŠK Slovan Bratislava B": ("Слован Братислава Б", "Слован Братислава Б"),
    "OFK Dynamo Malženice": ("Динамо Мальженице", "Динамо Мальженіце"),
    "MFK Bytča": ("Битча", "Битча"),
    "FK Humenné": ("Гуменне", "Гуменне"),
    "MFK Zvolen": ("Зволен", "Зволен"),
    "Soroksár SC": ("Шорокшар", "Шорокшар"),
    "Tiszakécskei LC": ("Тисакечке", "Тисакечке"),
    "Kecskeméti TE": ("Кечкемет", "Кечкемет"),
    "Gyirmót FC Győr": ("Дьирмот Дьёр", "Дьїрмот Дьйор"),
    "FC Ajka": ("Айка", "Айка"),
    "Karcagi SC": ("Карцаг", "Карцаг"),
    "Videoton FC Fehérvár": ("Видеотон Фехервар", "Відеотон Фегервар"),
    "Mezőkövesd Zsóry FC": ("Мезёкёвешд", "Мезекевешд"),
    "Szentlőrinc SE": ("Сентлёринц", "Сентлерінц"),
    "FC Nagykanizsa": ("Надьканижа", "Надьканіжа"),
    "BVSC-Zugló": ("БВСК-Зугло", "БВСК-Зугло"),
    "Aqvital FC Csákvár": ("Чаквар", "Чаквар"),
    "NK Jadran Luka Ploče": ("Ядран Лука Плоче", "Ядран Лука Плоче"),
    "NK BSK Bijelo Brdo": ("БСК Биело-Брдо", "БСК Бієло-Брдо"),
    "HNK Segesta": ("Сегеста", "Сегеста"),
    "NK Mladost Ždralovi": ("Младост Ждралови", "Младост Ждралові"),
    "NK Sesvete": ("Сесвете", "Сесвете"),
    "GNK Dinamo Zagreb II": ("Динамо Загреб II", "Динамо Загреб II"),
    "NK Dubrava Tim Kabel": ("Дубрава Тим Кабел", "Дубрава Тім Кабел"),
    "NK Karlovac 1919": ("Карловац 1919", "Карловац 1919"),
    "NK Hrvace": ("Хрваце", "Грваце"),
    "NK Kustošija": ("Кустошия", "Кустошія"),
    "OFK Vršac": ("ОФК Вршац", "ОФК Вршаць"),
    "FK Teleoptik": ("Телеоптик", "Телеоптік"),
    "FK Jedinstvo Ub": ("Единство Уб", "Єдинство Уб"),
    "FK Metalac Gornji Milanovac": ("Металац Горни-Милановац", "Металац Горні-Милановац"),
    "FK Bor 1919": ("Бор 1919", "Бор 1919"),
    "FK Smederevo 1924": ("Смедерево 1924", "Смедерево 1924"),
    "FK Borac 1926 Čačak": ("Борац 1926 Чачак", "Борац 1926 Чачак"),
    "FK Voždovac": ("Вождовац", "Вождовац"),
    "SU Dinamo Jug": ("Динамо Юг", "Динамо Юг"),
    "FK Loznica": ("Лозница", "Лозниця"),
    "FK Naftagas Elemir": ("Нафтагас Элемир", "Нафтагас Елемір"),
    "GFK Dubočica 1923": ("Дубочица 1923", "Дубочіца 1923"),
    "FK Proleter 023": ("Пролетер 023", "Пролетер 023"),
    "ND Dravinja": ("Дравиня", "Дравіня"),
    "ND Bilje": ("Билье", "Більє"),
    "NK Jadran Dekani": ("Ядран Декани", "Ядран Декані"),
    "ND Slovan Ljubljana": ("Слован Любляна", "Слован Любляна"),
    "ŠD Jesenice": ("Есенице", "Єсеніце"),
    "NK Brežice 1919": ("Брежице 1919", "Брежице 1919"),
    "NK Vrhnika": ("Врхника", "Врхніка"),
    "Akademisk Boldklub": ("Академиск", "Академіск"),
    "Falkenbergs FF": ("Фалькенберг", "Фалькенберг"),
    "IK Brage": ("Браге", "Браге"),
    "IK Oddevold": ("Уддевольд", "Уддевольд"),
    "Ljungskile SK": ("Юнгшиле", "Юнгшіле"),
    "Nordic United FC": ("Нордик Юнайтед", "Нордік Юнайтед"),
    "Norrby IF": ("Норрбю", "Норрбю"),
    "Östersunds FK": ("Эстерсунд", "Естерсунд"),
    "Sandvikens IF": ("Сандвикен", "Сандвікен"),
    "Varbergs BoIS": ("Варберг", "Варберг"),
    "Egersunds IK": ("Эгерсунн", "Егерсунн"),
    "IL Hødd": ("Хёдд", "Гедд"),
    "Lyn Oslo": ("Люн Осло", "Люн Осло"),
    "Raufoss IL": ("Рауфосс", "Рауфосс"),
    "Sandnes Ulf": ("Саннес Ульф", "Саннес Ульф"),
    "Stabæk Fotball": ("Стабек", "Стабек"),
    "Strømmen IF": ("Стрёммен", "Стреммен"),
    "Åsane Fotball": ("Осане", "Осане"),
    "Klubi 04": ("Клуби 04", "Клубі 04"),
    "Käpylän Pallo": ("КяПя Хельсинки", "КяПя Гельсінкі"),
    "SJK Akatemia": ("СИК Академия", "СІК Академія"),
    "Ægir Þorlákshöfn": ("Эгир Торлауксхёбн", "Егір Торлауксгебн"),
    "ÍF Grótta": ("Гротта", "Гротта"),
    "Leiknir Reykjavík": ("Лейкнир Рейкьявик", "Лейкнір Рейк'явік"),
    "UMF Njarðvík": ("Ньярдвик", "Ньярдвік"),
    "ÍR Reykjavík": ("ИР Рейкьявик", "ІР Рейк'явік"),
    "Þróttur Reykjavík": ("Троттюр Рейкьявик", "Троттюр Рейк'явік"),
    "Völsungur Húsavík": ("Вёльсунгюр Хусавик", "Вельсунгур Гусавік"),
    "FK VIAGEM Ústí nad Labem": ("Усти-над-Лабем", "Усті-над-Лабем"),
    "Slezský FC Opava": ("Опава", "Опава"),
    "FC Tatran Prešov": ("Татран Прешов", "Татран Пряшів"),
    "Szeged-Csanád Grosics Akadémia": ("Сегед-Чанад", "Сегед-Чанад"),
    "RFK Grafičar Beograd": ("Графичар Белград", "Графічар Белград"),
    "ND Primorje Ajdovščina": ("Приморье Айдовшчина", "Примор'є Айдовщина"),
    "UMF Afturelding": ("Афтюрединг", "Афтюредінг"),
    "UMF Grindavík": ("Гриндавик", "Гріндавік"),
    "ÍF Vestri": ("Вестри", "Вестрі"),
}

ALIASES = (
    ("SK Prostejov", "Простейов", "Простейов"),
    ("Banik Ostrava B", "Баник Острава Б", "Банік Острава Б"),
    ("FC Vlasim", "Влашим", "Влашим"),
    ("FC Sellier Bellot Vlasim", "Влашим", "Влашим"),
    ("FC Taborsko", "Таборско", "Таборсько"),
    ("Arsenal Ceska Lipa", "Арсенал Ческа-Липа", "Арсенал Чеська-Липа"),
    ("FK Trinec", "Тршинец", "Тржинець"),
    ("Pribram", "Пршибрам", "Пржибрам"),
    ("FK Pribram", "Пршибрам", "Пржибрам"),
    ("Hanacka Slavia Kromeriz", "Ганацка Славия Кромержиж", "Ганацька Славія Кромержиж"),
    ("Kladno", "Кладно", "Кладно"),
    ("Slavia Prague B", "Славия Прага Б", "Славія Прага Б"),
    ("Povazska Bystrica", "Поважска-Бистрица", "Поважська-Бистриця"),
    ("Pohronie", "Погронье", "Погроньє"),
    ("Zilina B", "Жилина Б", "Жиліна Б"),
    ("Inter Bratislava", "Интер Братислава", "Інтер Братислава"),
    ("Slovan Galanta", "Слован Галанта", "Слован Галанта"),
    ("Banik Lehota pod Vtacnikom", "Баник Легота-под-Втачником", "Банік Легота-под-Втачніком"),
    ("Slovan Bratislava B", "Слован Братислава Б", "Слован Братислава Б"),
    ("Dynamo Malzenice", "Динамо Мальженице", "Динамо Мальженіце"),
    ("Bytca", "Битча", "Битча"),
    ("Humenne", "Гуменне", "Гуменне"),
    ("Zvolen", "Зволен", "Зволен"),
    ("Soroksar SC", "Шорокшар", "Шорокшар"),
    ("Tiszakecske", "Тисакечке", "Тисакечке"),
    ("Kecskemeti TE", "Кечкемет", "Кечкемет"),
    ("Gyirmot FC Gyor", "Дьирмот Дьёр", "Дьїрмот Дьйор"),
    ("Ajka", "Айка", "Айка"),
    ("Karcag", "Карцаг", "Карцаг"),
    ("Videoton", "Видеотон Фехервар", "Відеотон Фегервар"),
    ("Mezokovesd", "Мезёкёвешд", "Мезекевешд"),
    ("Szentlorinc", "Сентлёринц", "Сентлерінц"),
)


class EuropeanSecondDivisionDisplayLocaleTests(SimpleTestCase):
    def test_all_second_division_names(self):
        self.assertEqual(len(EXPECTED), 100)
        for name, (ru, uk) in EXPECTED.items():
            with self.subTest(name=name):
                self.assertEqual(localize_entity_name(name, "team", "ru"), ru)
                self.assertEqual(localize_entity_name(name, "team", "uk"), uk)

    def test_safe_provider_aliases(self):
        for name, ru, uk in ALIASES:
            with self.subTest(alias=name):
                self.assertEqual(localize_entity_name(name, "team", "ru"), ru)
                self.assertEqual(localize_entity_name(name, "team", "uk"), uk)

    def test_no_youth_inheritance_or_phonetic_guessing(self):
        for language in ("ru", "uk"):
            self.assertEqual(
                localize_entity_name("Unknown 2nd League FC 2026", "team", language),
                "Unknown 2nd League FC 2026",
            )
            self.assertEqual(
                localize_entity_name("FK Třinec U19", "team", language),
                "FK Třinec U19",
            )
