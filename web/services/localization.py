from django.utils.translation import get_language


COUNTRY_RU = {'England': 'Англия', 'Spain': 'Испания', 'Italy': 'Италия', 'Germany': 'Германия', 'France': 'Франция', 'Ukraine': 'Украина', 'Portugal': 'Португалия', 'Netherlands': 'Нидерланды', 'Belgium': 'Бельгия', 'Scotland': 'Шотландия', 'Turkey': 'Турция', 'Greece': 'Греция', 'Austria': 'Австрия', 'Switzerland': 'Швейцария', 'Poland': 'Польша', 'Czech-Republic': 'Чехия', 'Czech Republic': 'Чехия', 'Croatia': 'Хорватия', 'Serbia': 'Сербия', 'Denmark': 'Дания', 'Norway': 'Норвегия', 'Sweden': 'Швеция', 'Finland': 'Финляндия', 'Romania': 'Румыния', 'Bulgaria': 'Болгария', 'Hungary': 'Венгрия', 'Slovakia': 'Словакия', 'Slovenia': 'Словения', 'Brazil': 'Бразилия', 'Argentina': 'Аргентина', 'USA': 'США', 'United States': 'США', 'Mexico': 'Мексика', 'Japan': 'Япония', 'China': 'Китай', 'Australia': 'Австралия', 'Albania': 'Албания', 'Algeria': 'Алжир', 'Andorra': 'Андорра', 'Angola': 'Ангола', 'Antigua-And-Barbuda': 'Антигуа и Барбуда', 'Armenia': 'Армения', 'Aruba': 'Аруба', 'Azerbaijan': 'Азербайджан', 'Bahrain': 'Бахрейн', 'Bangladesh': 'Бангладеш', 'Barbados': 'Барбадос', 'Belarus': 'Беларусь', 'Belize': 'Белиз', 'Benin': 'Бенин', 'Bermuda': 'Бермуды', 'Bhutan': 'Бутан', 'Bolivia': 'Боливия', 'Bosnia': 'Босния и Герцеговина', 'Botswana': 'Ботсвана', 'Burkina-Faso': 'Буркина-Фасо', 'Burundi': 'Бурунди', 'Cambodia': 'Камбоджа', 'Cameroon': 'Камерун', 'Canada': 'Канада', 'Chile': 'Чили', 'Chinese-Taipei': 'Китайский Тайбэй', 'Colombia': 'Колумбия', 'Congo': 'Конго', 'Congo-DR': 'ДР Конго', 'Costa-Rica': 'Коста-Рика', 'Crimea': 'Крым', 'Cuba': 'Куба', 'Curacao': 'Кюрасао', 'Cyprus': 'Кипр', 'Dominican-Republic': 'Доминиканская Республика', 'Ecuador': 'Эквадор', 'Egypt': 'Египет', 'El-Salvador': 'Сальвадор', 'Estonia': 'Эстония', 'Eswatini': 'Эсватини', 'Ethiopia': 'Эфиопия', 'Faroe-Islands': 'Фарерские острова', 'Fiji': 'Фиджи', 'Gabon': 'Габон', 'Gambia': 'Гамбия', 'Georgia': 'Грузия', 'Ghana': 'Гана', 'Gibraltar': 'Гибралтар', 'Grenada': 'Гренада', 'Guadeloupe': 'Гваделупа', 'Guatemala': 'Гватемала', 'Guinea': 'Гвинея', 'Haiti': 'Гаити', 'Honduras': 'Гондурас', 'Hong-Kong': 'Гонконг', 'Iceland': 'Исландия', 'India': 'Индия', 'Indonesia': 'Индонезия', 'Iran': 'Иран', 'Iraq': 'Ирак', 'Ireland': 'Ирландия', 'Israel': 'Израиль', 'Ivory-Coast': "Кот-д'Ивуар", 'Jamaica': 'Ямайка', 'Jordan': 'Иордания', 'Kazakhstan': 'Казахстан', 'Kenya': 'Кения', 'Kosovo': 'Косово', 'Kuwait': 'Кувейт', 'Kyrgyzstan': 'Кыргызстан', 'Laos': 'Лаос', 'Latvia': 'Латвия', 'Lebanon': 'Ливан', 'Lesotho': 'Лесото', 'Liberia': 'Либерия', 'Libya': 'Ливия', 'Liechtenstein': 'Лихтенштейн', 'Lithuania': 'Литва', 'Luxembourg': 'Люксембург', 'Macao': 'Макао', 'Macedonia': 'Северная Македония', 'Malawi': 'Малави', 'Malaysia': 'Малайзия', 'Maldives': 'Мальдивы', 'Mali': 'Мали', 'Malta': 'Мальта', 'Mauritania': 'Мавритания', 'Mauritius': 'Маврикий', 'Moldova': 'Молдова', 'Mongolia': 'Монголия', 'Montenegro': 'Черногория', 'Morocco': 'Марокко', 'Myanmar': 'Мьянма', 'Namibia': 'Намибия', 'Nepal': 'Непал', 'New-Zealand': 'Новая Зеландия', 'Nicaragua': 'Никарагуа', 'Nigeria': 'Нигерия', 'Northern-Ireland': 'Северная Ирландия', 'Oman': 'Оман', 'Pakistan': 'Пакистан', 'Palestine': 'Палестина', 'Panama': 'Панама', 'Paraguay': 'Парагвай', 'Peru': 'Перу', 'Philippines': 'Филиппины', 'Qatar': 'Катар', 'Russia': 'Россия', 'Rwanda': 'Руанда', 'San-Marino': 'Сан-Марино', 'Saudi-Arabia': 'Саудовская Аравия', 'Senegal': 'Сенегал', 'Singapore': 'Сингапур', 'Somalia': 'Сомали', 'South-Africa': 'Южная Африка', 'South-Korea': 'Южная Корея', 'Sudan': 'Судан', 'Suriname': 'Суринам', 'Syria': 'Сирия', 'Tajikistan': 'Таджикистан', 'Tanzania': 'Танзания', 'Thailand': 'Таиланд', 'Togo': 'Того', 'Trinidad-And-Tobago': 'Тринидад и Тобаго', 'Tunisia': 'Тунис', 'Turkmenistan': 'Туркменистан', 'Uganda': 'Уганда', 'United-Arab-Emirates': 'Объединённые Арабские Эмираты', 'Uruguay': 'Уругвай', 'Uzbekistan': 'Узбекистан', 'Venezuela': 'Венесуэла', 'Vietnam': 'Вьетнам', 'Wales': 'Уэльс', 'Yemen': 'Йемен', 'Zambia': 'Замбия', 'Zimbabwe': 'Зимбабве', 'World': 'Мир'}

COUNTRY_UK = {'Albania': 'Албанія', 'Algeria': 'Алжир', 'Andorra': 'Андорра', 'Angola': 'Ангола', 'Antigua-And-Barbuda': 'Антигуа і Барбуда', 'Argentina': 'Аргентина', 'Armenia': 'Вірменія', 'Aruba': 'Аруба', 'Australia': 'Австралія', 'Austria': 'Австрія', 'Azerbaijan': 'Азербайджан', 'Bahrain': 'Бахрейн', 'Bangladesh': 'Бангладеш', 'Barbados': 'Барбадос', 'Belarus': 'Білорусь', 'Belgium': 'Бельгія', 'Belize': 'Беліз', 'Benin': 'Бенін', 'Bermuda': 'Бермуди', 'Bhutan': 'Бутан', 'Bolivia': 'Болівія', 'Bosnia': 'Боснія і Герцеговина', 'Botswana': 'Ботсвана', 'Brazil': 'Бразилія', 'Bulgaria': 'Болгарія', 'Burkina-Faso': 'Буркіна-Фасо', 'Burundi': 'Бурунді', 'Cambodia': 'Камбоджа', 'Cameroon': 'Камерун', 'Canada': 'Канада', 'Chile': 'Чилі', 'China': 'Китай', 'Chinese-Taipei': 'Китайський Тайбей', 'Colombia': 'Колумбія', 'Congo': 'Конго', 'Congo-DR': 'ДР Конго', 'Costa-Rica': 'Коста-Рика', 'Crimea': 'Крим', 'Croatia': 'Хорватія', 'Cuba': 'Куба', 'Curacao': 'Кюрасао', 'Cyprus': 'Кіпр', 'Czech-Republic': 'Чехія', 'Czech Republic': 'Чехія', 'Denmark': 'Данія', 'Dominican-Republic': 'Домініканська Республіка', 'Ecuador': 'Еквадор', 'Egypt': 'Єгипет', 'El-Salvador': 'Сальвадор', 'England': 'Англія', 'Estonia': 'Естонія', 'Eswatini': 'Есватіні', 'Ethiopia': 'Ефіопія', 'Faroe-Islands': 'Фарерські острови', 'Fiji': 'Фіджі', 'Finland': 'Фінляндія', 'France': 'Франція', 'Gabon': 'Габон', 'Gambia': 'Гамбія', 'Georgia': 'Грузія', 'Germany': 'Німеччина', 'Ghana': 'Гана', 'Gibraltar': 'Гібралтар', 'Greece': 'Греція', 'Grenada': 'Гренада', 'Guadeloupe': 'Гваделупа', 'Guatemala': 'Гватемала', 'Guinea': 'Гвінея', 'Haiti': 'Гаїті', 'Honduras': 'Гондурас', 'Hong-Kong': 'Гонконг', 'Hungary': 'Угорщина', 'Iceland': 'Ісландія', 'India': 'Індія', 'Indonesia': 'Індонезія', 'Iran': 'Іран', 'Iraq': 'Ірак', 'Ireland': 'Ірландія', 'Israel': 'Ізраїль', 'Italy': 'Італія', 'Ivory-Coast': "Кот-д'Івуар", 'Jamaica': 'Ямайка', 'Japan': 'Японія', 'Jordan': 'Йорданія', 'Kazakhstan': 'Казахстан', 'Kenya': 'Кенія', 'Kosovo': 'Косово', 'Kuwait': 'Кувейт', 'Kyrgyzstan': 'Киргизстан', 'Laos': 'Лаос', 'Latvia': 'Латвія', 'Lebanon': 'Ліван', 'Lesotho': 'Лесото', 'Liberia': 'Ліберія', 'Libya': 'Лівія', 'Liechtenstein': 'Ліхтенштейн', 'Lithuania': 'Литва', 'Luxembourg': 'Люксембург', 'Macao': 'Макао', 'Macedonia': 'Північна Македонія', 'Malawi': 'Малаві', 'Malaysia': 'Малайзія', 'Maldives': 'Мальдіви', 'Mali': 'Малі', 'Malta': 'Мальта', 'Mauritania': 'Мавританія', 'Mauritius': 'Маврикій', 'Mexico': 'Мексика', 'Moldova': 'Молдова', 'Mongolia': 'Монголія', 'Montenegro': 'Чорногорія', 'Morocco': 'Марокко', 'Myanmar': "М'янма", 'Namibia': 'Намібія', 'Nepal': 'Непал', 'Netherlands': 'Нідерланди', 'New-Zealand': 'Нова Зеландія', 'Nicaragua': 'Нікарагуа', 'Nigeria': 'Нігерія', 'Northern-Ireland': 'Північна Ірландія', 'Norway': 'Норвегія', 'Oman': 'Оман', 'Pakistan': 'Пакистан', 'Palestine': 'Палестина', 'Panama': 'Панама', 'Paraguay': 'Парагвай', 'Peru': 'Перу', 'Philippines': 'Філіппіни', 'Poland': 'Польща', 'Portugal': 'Португалія', 'Qatar': 'Катар', 'Romania': 'Румунія', 'Russia': 'Росія', 'Rwanda': 'Руанда', 'San-Marino': 'Сан-Марино', 'Saudi-Arabia': 'Саудівська Аравія', 'Scotland': 'Шотландія', 'Senegal': 'Сенегал', 'Serbia': 'Сербія', 'Singapore': 'Сінгапур', 'Slovakia': 'Словаччина', 'Slovenia': 'Словенія', 'Somalia': 'Сомалі', 'South-Africa': 'Південна Африка', 'South-Korea': 'Південна Корея', 'Spain': 'Іспанія', 'Sudan': 'Судан', 'Suriname': 'Суринам', 'Sweden': 'Швеція', 'Switzerland': 'Швейцарія', 'Syria': 'Сирія', 'Tajikistan': 'Таджикистан', 'Tanzania': 'Танзанія', 'Thailand': 'Таїланд', 'Togo': 'Того', 'Trinidad-And-Tobago': 'Тринідад і Тобаго', 'Tunisia': 'Туніс', 'Turkey': 'Туреччина', 'Turkmenistan': 'Туркменістан', 'Uganda': 'Уганда', 'Ukraine': 'Україна', 'United-Arab-Emirates': "Об'єднані Арабські Емірати", 'United States': 'США', 'Uruguay': 'Уругвай', 'USA': 'США', 'Uzbekistan': 'Узбекистан', 'Venezuela': 'Венесуела', 'Vietnam': "В'єтнам", 'Wales': 'Уельс', 'World': 'Світ', 'Yemen': 'Ємен', 'Zambia': 'Замбія', 'Zimbabwe': 'Зімбабве'}

COUNTRY_EN = {'Antigua-And-Barbuda': 'Antigua and Barbuda', 'Bosnia': 'Bosnia and Herzegovina', 'Burkina-Faso': 'Burkina Faso', 'Chinese-Taipei': 'Chinese Taipei', 'Congo-DR': 'DR Congo', 'Costa-Rica': 'Costa Rica', 'Curacao': 'Curaçao', 'Czech-Republic': 'Czech Republic', 'Dominican-Republic': 'Dominican Republic', 'El-Salvador': 'El Salvador', 'Faroe-Islands': 'Faroe Islands', 'Hong-Kong': 'Hong Kong', 'Ivory-Coast': 'Ivory Coast', 'Macedonia': 'North Macedonia', 'New-Zealand': 'New Zealand', 'Northern-Ireland': 'Northern Ireland', 'San-Marino': 'San Marino', 'Saudi-Arabia': 'Saudi Arabia', 'South-Africa': 'South Africa', 'South-Korea': 'South Korea', 'Trinidad-And-Tobago': 'Trinidad and Tobago', 'United-Arab-Emirates': 'United Arab Emirates'}


FAVORITE_NAMES = {
    "ru": {
        "39": "Премьер-лига",
        "140": "Ла Лига",
        "135": "Серия A",
        "78": "Бундеслига",
        "61": "Лига 1",
        "333": "Премьер-лига",
    },
    "uk": {
        "39": "Прем'єр-ліга",
        "140": "Ла Ліга",
        "135": "Серія A",
        "78": "Бундесліга",
        "61": "Ліга 1",
        "333": "Прем'єр-ліга",
    },
}


EUROPE_NAMES = {
    "ru": "Европа",
    "uk": "Європа",
    "en": "Europe",
}


def language_code():
    return (get_language() or "ru").split("-", 1)[0].lower()


def country_name(source):
    if not source:
        return None

    language = language_code()

    if language == "ru":
        return COUNTRY_RU.get(
            source,
            COUNTRY_EN.get(source, source.replace("-", " ")),
        )

    if language == "uk":
        return COUNTRY_UK.get(
            source,
            COUNTRY_EN.get(source, source.replace("-", " ")),
        )

    return COUNTRY_EN.get(
        source,
        source.replace("-", " "),
    )


def favorite_name(api_id, default_name):
    language = language_code()

    return (
        FAVORITE_NAMES
        .get(language, {})
        .get(str(api_id), default_name)
    )


def europe_name():
    return EUROPE_NAMES.get(
        language_code(),
        EUROPE_NAMES["en"],
    )
