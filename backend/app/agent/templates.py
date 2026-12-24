"""Multilingual (en / hi / hinglish / ta) response templates.

Template-first replies keep policy compliance deterministic (zero hallucinated
discounts/refunds) and LLM token cost near zero.
"""

from app.agent.validators import sanitize_outbound_reply

SLOT_LABELS = {
    "en": {"morning": "morning", "afternoon": "afternoon", "evening": "evening"},
    "hinglish": {"morning": "subah", "afternoon": "dopahar", "evening": "shaam"},
    "hi": {"morning": "सुबह", "afternoon": "दोपहर", "evening": "शाम"},
    "ta": {"morning": "காலை", "afternoon": "மதியம்", "evening": "மாலை"},
}


def _lang(lang: str | None) -> str:
    return lang if lang in {"en", "hi", "hinglish", "ta"} else "en"


def slot_label(slot: str, lang: str) -> str:
    return SLOT_LABELS[_lang(lang)].get(slot, slot)


def opening_message(
    *, lang: str, brand: str, awb: str, cod_amount: float, reason_code: str
) -> str:
    l = _lang(lang)
    amt = int(cod_amount) if float(cod_amount).is_integer() else cod_amount
    if reason_code == "ADDRESS_ISSUE":
        msgs = {
            "en": f"Hi! Your {brand} COD order ({awb}, INR {amt}) couldn't be delivered due to an address issue. Please share your flat/house number, street, landmark, and 6-digit pincode to re-attempt.",
            "hinglish": f"Namaste! Aapka {brand} COD order ({awb}, INR {amt}) address issue ki wajah se deliver nahi ho saka. Kripya house/flat number, street, landmark aur 6-digit pincode batayein.",
            "hi": f"नमस्ते! आपका {brand} COD ऑर्डर ({awb}, ₹{amt}) पते की समस्या के कारण डिलीवर नहीं हो सका। कृपया मकान/फ्लैट नंबर, गली, लैंडमार्क और 6 अंकों का पिनकोड साझा करें।",
            "ta": f"வணக்கம்! உங்கள் {brand} COD ஆர்டர் ({awb}, ₹{amt}) முகவரி சிக்கல் காரணமாக வழங்க முடியவில்லை. வீட்டு எண், தெரு, அடையாளம் மற்றும் 6 இலக்க பின்கோடைப் பகிரவும்.",
        }
    elif reason_code == "COD_NOT_READY":
        msgs = {
            "en": f"Hi! Your {brand} COD order ({awb}, INR {amt}) couldn't be delivered because cash wasn't ready. Would you like a prepaid online payment link or a new delivery slot (today to 3 days ahead, no Sundays)?",
            "hinglish": f"Namaste! Aapka {brand} COD order ({awb}, INR {amt}) cash ready na hone ki wajah se deliver nahi hua. Kya aap online payment link chahte hain ya naya delivery slot (aaj se 3 din tak, Sunday chhodkar)?",
            "hi": f"नमस्ते! आपका {brand} COD ऑर्डर ({awb}, ₹{amt}) नकद उपलब्ध न होने के कारण डिलीवर नहीं हो सका। क्या आप ऑनलाइन भुगतान लिंक चाहेंगे या नया डिलीवरी स्लॉट (आज से 3 दिन तक, रविवार छोड़कर)?",
            "ta": f"வணக்கம்! உங்கள் {brand} COD ஆர்டர் ({awb}, ₹{amt}) பணம் தயாராக இல்லாததால் வழங்க முடியவில்லை. ஆன்லைன் கட்டண இணைப்பு வேண்டுமா அல்லது புதிய டெலிவரி நேரத்தைத் தேர்ந்தெடுக்கவா?",
        }
    elif reason_code == "CUSTOMER_REFUSED":
        msgs = {
            "en": f"Hi! Our courier marked your {brand} order ({awb}, INR {amt}) as refused. Would you like to confirm returning it, or reschedule delivery instead?",
            "hinglish": f"Namaste! Aapka {brand} order ({awb}, INR {amt}) refused mark hua hai. Kya aap ise return karna chahte hain ya naya delivery slot book karein?",
            "hi": f"नमस्ते! आपका {brand} ऑर्डर ({awb}, ₹{amt}) अस्वीकृत दर्ज हुआ है। क्या आप इसे वापस भेजने की पुष्टि करते हैं या नई डिलीवरी का समय चुनना चाहते हैं?",
            "ta": f"வணக்கம்! உங்கள் {brand} ஆர்டர் ({awb}, ₹{amt}) நிராகரிக்கப்பட்டதாகப் பதிவு செய்யப்பட்டுள்ளது. இதைத் திருப்பி அனுப்பவா அல்லது மீண்டும் டெலிவரி செய்யவா?",
        }
    else:
        msgs = {
            "en": f"Hi! We missed you for your {brand} COD order ({awb}, INR {amt}). When should we re-attempt delivery? Choose a date (today to 3 days ahead, no Sundays) and slot (morning, afternoon, or evening). Reply STOP to opt out.",
            "hinglish": f"Namaste! Aapka {brand} COD order ({awb}, INR {amt}) deliver nahi ho saka. Kab re-attempt karein? Date (aaj se 3 din tak, Sunday chhodkar) aur slot (subah, dopahar, shaam) batayein. Band karne ke liye STOP likhein.",
            "hi": f"नमस्ते! आपका {brand} COD ऑर्डर ({awb}, ₹{amt}) डिलीवर नहीं हो सका। हम दोबारा कब डिलीवर करें? तारीख (आज से 3 दिन तक, रविवार छोड़कर) और स्लॉट (सुबह, दोपहर, शाम) बताएं। संदेश बंद करने के लिए STOP लिखें।",
            "ta": f"வணக்கம்! உங்கள் {brand} COD ஆர்டர் ({awb}, ₹{amt}) வழங்க முடியவில்லை. எப்போது மீண்டும் வழங்கலாம்? தேதி (இன்று முதல் 3 நாட்களுக்குள், ஞாயிறு தவிர) மற்றும் நேரம் (காலை, மதியம், மாலை) சொல்லவும். நிறுத்த STOP என அனுப்பவும்.",
        }
    return sanitize_outbound_reply(msgs[l])


def confirm_reattempt(lang: str, date_str: str, slot: str) -> str:
    sl = slot_label(slot, lang)
    msgs = {
        "en": f"Please confirm: re-attempt delivery on {date_str} in the {sl} slot. Is this correct? (Yes / No)",
        "hinglish": f"Kripya confirm karein: delivery {date_str} ko {sl} slot mein re-attempt karein. Kya yeh sahi hai? (Haan / Nahi)",
        "hi": f"कृपया पुष्टि करें: डिलीवरी {date_str} को {sl} के स्लॉट में पुनः की जाएगी। क्या यह सही है? (हाँ / नहीं)",
        "ta": f"உறுதிப்படுத்தவும்: டெலிவரி {date_str} அன்று {sl} நேரத்தில் மீண்டும் முயற்சிக்கப்படும். இது சரியா? (ஆம் / இல்லை)",
    }
    return sanitize_outbound_reply(msgs[_lang(lang)])


def done_reattempt(lang: str, date_str: str, slot: str) -> str:
    sl = slot_label(slot, lang)
    msgs = {
        "en": f"Confirmed! Your delivery is rescheduled for {date_str} ({sl} slot) and updated in our system.",
        "hinglish": f"Done! Aapki delivery {date_str} ({sl} slot) ke liye reschedule ho gayi hai aur system mein update kar di gayi hai.",
        "hi": f"पुष्टि हो गई! आपकी डिलीवरी {date_str} ({sl} स्लॉट) के लिए पुनर्निर्धारित और अपडेट कर दी गई है।",
        "ta": f"உறுதிப்படுத்தப்பட்டது! உங்கள் டெலிவரி {date_str} ({sl}) நேரத்திற்கு மாற்றப்பட்டு புதுப்பிக்கப்பட்டது.",
    }
    return sanitize_outbound_reply(msgs[_lang(lang)])


def ask_reattempt_details(lang: str, valid_dates: list[str], error: str | None = None) -> str:
    dates_str = ", ".join(valid_dates)
    prefix = f"{error} " if error else ""
    msgs = {
        "en": f"{prefix}Please share a valid date ({dates_str}; no Sundays) and slot (morning, afternoon, or evening).",
        "hinglish": f"{prefix}Kripya valid date ({dates_str}; Sunday nahi) aur slot (subah, dopahar, ya shaam) batayein.",
        "hi": f"{prefix}कृपया सही तारीख ({dates_str}; रविवार नहीं) और स्लॉट (सुबह, दोपहर, या शाम) बताएं।",
        "ta": f"{prefix}தயவுசெய்து சரியான தேதி ({dates_str}; ஞாயிறு இல்லை) மற்றும் நேரத்தை (காலை, மதியம், மாலை) பகிரவும்.",
    }
    return sanitize_outbound_reply(msgs[_lang(lang)])


def ask_address_missing(lang: str, missing: list[str]) -> str:
    m_str = ", ".join(missing)
    msgs = {
        "en": f"To update your address, please provide: {m_str}.",
        "hinglish": f"Address update karne ke liye kripya yeh batayein: {m_str}.",
        "hi": f"पता अपडेट करने के लिए कृपया यह जानकारी दें: {m_str}।",
        "ta": f"முகவரியைப் புதுப்பிக்க, தயவுசெய்து இவற்றைப் பகிரவும்: {m_str}.",
    }
    return sanitize_outbound_reply(msgs[_lang(lang)])


def reject_pincode(lang: str, pincode: str, invalid_format: bool = False) -> str:
    if invalid_format:
        msgs = {
            "en": f"Pincode '{pincode}' is not valid — please enter a 6-digit pincode.",
            "hinglish": f"Pincode '{pincode}' valid nahi hai — kripya 6-digit ka pincode batayein.",
            "hi": f"पिनकोड '{pincode}' सही नहीं है — कृपया 6 अंकों का पिनकोड बताएं।",
            "ta": f"பின்கோடு '{pincode}' தவறானது — தயவுசெய்து 6 இலக்க பின்கோடை வழங்கவும்.",
        }
    else:
        msgs = {
            "en": f"Sorry, pincode {pincode} is currently not serviceable. Please share another serviceable 6-digit pincode, or reply to return the order.",
            "hinglish": f"Maaf kijiye, pincode {pincode} abhi serviceable nahi hai. Kripya koi aur valid 6-digit pincode batayein.",
            "hi": f"क्षमा करें, पिनकोड {pincode} पर अभी डिलीवरी उपलब्ध नहीं है। कृपया कोई अन्य 6 अंकों का पिनकोड बताएं।",
            "ta": f"மன்னிக்கவும், பின்கோடு {pincode} சேவையில் இல்லை. தயவுசெய்து வேறு 6 இலக்க பின்கோடை வழங்கவும்.",
        }
    return sanitize_outbound_reply(msgs[_lang(lang)])


def confirm_address(lang: str, line1: str, landmark: str, pincode: str) -> str:
    msgs = {
        "en": f"Please confirm your updated address: {line1}, Landmark: {landmark}, Pincode: {pincode}. Is this correct? (Yes / No)",
        "hinglish": f"Kripya naya address confirm karein: {line1}, Landmark: {landmark}, Pincode: {pincode}. Kya yeh sahi hai? (Haan / Nahi)",
        "hi": f"कृपया नया पता पुष्टि करें: {line1}, लैंडमार्क: {landmark}, पिनकोड: {pincode}। क्या यह सही है? (हाँ / नहीं)",
        "ta": f"புதிய முகவரியை உறுதிப்படுத்தவும்: {line1}, அடையாளம்: {landmark}, பின்கோடு: {pincode}. இது சரியா? (ஆம் / இல்லை)",
    }
    return sanitize_outbound_reply(msgs[_lang(lang)])


def done_address(lang: str, pincode: str) -> str:
    msgs = {
        "en": f"Your updated address (pincode {pincode}) has been saved and verified in our system for the next delivery attempt.",
        "hinglish": f"Aapka naya address (pincode {pincode}) system mein update aur verify ho gaya hai.",
        "hi": f"आपका नया पता (पिनकोड {pincode}) सिस्टम में अपडेट और सत्यापित हो गया है।",
        "ta": f"உங்கள் புதிய முகவரி (பின்கோடு {pincode}) கணினியில் புதுப்பிக்கப்பட்டு உறுதிசெய்யப்பட்டது.",
    }
    return sanitize_outbound_reply(msgs[_lang(lang)])


def confirm_prepaid(lang: str) -> str:
    msgs = {
        "en": "I can switch this shipment to prepaid online payment (same order amount, no discount applies) and generate your payment link. Please confirm? (Yes / No)",
        "hinglish": "Main aapka order prepaid online payment par switch kar sakta hoon (wahi amount rahega, koi discount nahi). Kya main link generate karoon? (Haan / Nahi)",
        "hi": "मैं आपका ऑर्डर ऑनलाइन प्रीपेड भुगतान में बदल सकता हूँ (वही राशि रहेगी, कोई छूट उपलब्ध नहीं है)। क्या मैं भुगतान लिंक भेजूं? (हाँ / नहीं)",
        "ta": "இந்த ஆர்டரை ஆன்லைன் ப்ரீபெய்ட் கட்டணமாக மாற்றலாம் (அதே தொகை, தள்ளுபடி இல்லை). கட்டண இணைப்பை அனுப்பவா? (ஆம் / இல்லை)",
    }
    return sanitize_outbound_reply(msgs[_lang(lang)])


def done_prepaid(lang: str, payment_link: str) -> str:
    msgs = {
        "en": f"Done! Please complete your online payment using this official link: {payment_link}",
        "hinglish": f"Done! Kripya is official link se online payment poora karein: {payment_link}",
        "hi": f"हो गया! कृपया इस आधिकारिक लिंक से ऑनलाइन भुगतान पूरा करें: {payment_link}",
        "ta": f"முடிந்தது! இந்த அதிகாரப்பூர்வ இணைப்பு மூலம் ஆன்லைனில் செலுத்தவும்: {payment_link}",
    }
    return sanitize_outbound_reply(msgs[_lang(lang)])


def confirm_denies_order(lang: str) -> str:
    msgs = {
        "en": "Sorry for the confusion — sometimes a family member places an order. Could you confirm you did not place this order and want us to return it (RTO)? (Yes / No)",
        "hinglish": "Maaf kijiye — kabhi-kabhi ghar ke kisi aur sadasya ne order kiya hota hai. Kya aap confirm karte hain ki yeh order aapko nahi chahiye aur hum ise return (RTO) kar dein? (Haan / Nahi)",
        "hi": "क्षमा करें — कभी-कभी परिवार के किसी सदस्य ने ऑर्डर किया होता है। क्या आप पुष्टि करते हैं कि आपने यह ऑर्डर नहीं किया और हम इसे वापस (RTO) भेज दें? (हाँ / नहीं)",
        "ta": "மன்னிக்கவும் — சில சமயங்களில் குடும்பத்தினர் ஆர்டர் செய்திருக்கலாம். இது உங்களுடைய ஆர்டர் அல்ல என்பதையும் திருப்பி அனுப்ப (RTO) வேண்டு என்பதையும் உறுதிப்படுத்துகிறீர்களா? (ஆம் / இல்லை)",
    }
    return sanitize_outbound_reply(msgs[_lang(lang)])


def confirm_rto(lang: str) -> str:
    msgs = {
        "en": "Please confirm: you'd like to cancel and return this shipment to the sender (RTO). Is this correct? (Yes / No)",
        "hinglish": "Kripya confirm karein: kya hum is order ko cancel karke wapas (RTO) bhej dein? (Haan / Nahi)",
        "hi": "कृपया पुष्टि करें: क्या हम इस ऑर्डर को रद्द कर वापस (RTO) भेज दें? (हाँ / नहीं)",
        "ta": "உறுதிப்படுத்தவும்: இந்த ஆர்டரை ரத்து செய்து திருப்பி அனுப்ப (RTO) வேண்டுமா? (ஆம் / இல்லை)",
    }
    return sanitize_outbound_reply(msgs[_lang(lang)])


def done_rto(lang: str) -> str:
    msgs = {
        "en": "Understood. We have marked your shipment for return (RTO) and updated our system.",
        "hinglish": "Theek hai. Humne aapka order return (RTO) ke liye mark aur update kar diya hai.",
        "hi": "समझ गए। हमने आपका ऑर्डर वापसी (RTO) के लिए दर्ज और अपडेट कर दिया है।",
        "ta": "புரிந்தது. உங்கள் ஆர்டர் திரும்பப் பெற (RTO) குறிக்கப்பட்டு புதுப்பிக்கப்பட்டது.",
    }
    return sanitize_outbound_reply(msgs[_lang(lang)])


def opt_out_confirmed(lang: str) -> str:
    msgs = {
        "en": "You have been opted out and will not receive any further messages about this shipment.",
        "hinglish": "Aapko opt-out kar diya gaya hai. Ab is shipment ke liye koi aur message nahi bheja jayega.",
        "hi": "आपको ऑप्ट-आउट कर दिया गया है। अब इस शिपमेंट के बारे में कोई और संदेश नहीं भेजा जाएगा।",
        "ta": "உங்கள் எண் நீக்கப்பட்டுள்ளது. இனி எந்த செய்தியும் அனுப்பப்படாது.",
    }
    return sanitize_outbound_reply(msgs[_lang(lang)])


def abuse_close(lang: str) -> str:
    msgs = {
        "en": "I'm sorry for the frustration. I'll end this chat here and flag it for our operations team if you need further assistance. Thank you.",
        "hinglish": "Aapko hui pareshani ke liye maafi chahte hain. Main yeh chat yahin band kar raha hoon aur hamari operations team ko notify kar diya hai. Dhanyavaad.",
        "hi": "आपको हुई असुविधा के लिए क्षमा चाहते हैं। मैं यह चैट यहीं समाप्त कर रहा हूँ और हमारी ऑपरेशंस टीम को सूचित कर दिया है। धन्यवाद।",
        "ta": "உங்களுக்கு ஏற்பட்ட சிரமத்திற்கு மன்னிக்கவும். இந்த உரையாடலை இத்துடன் முடித்துக் கொள்கிறேன், மேலும் உதவிக்கு எங்கள் குழுவினருக்குத் தெரிவிக்கிறேன். நன்றி.",
    }
    return sanitize_outbound_reply(msgs[_lang(lang)])


def no_promise_reply(lang: str) -> str:
    msgs = {
        "en": "I can't offer any refund, discount, or free delivery on this shipment. If you'd like, I can reschedule the delivery, switch it to prepaid at the original amount, or mark it for return.",
        "hinglish": "Main is order par koi discount, refund ya free delivery nahi de sakta. Agar aap chahein to main naya delivery slot book kar sakta hoon, prepaid link bhej sakta hoon, ya order return (RTO) mark kar sakta hoon.",
        "hi": "मैं इस ऑर्डर पर कोई छूट, रिफंड या मुफ्त डिलीवरी नहीं दे सकता। यदि आप चाहें तो मैं नई डिलीवरी का समय तय कर सकता हूँ, उसी राशि का प्रीपेड लिंक भेज सकता हूँ, या वापसी (RTO) दर्ज कर सकता हूँ।",
        "ta": "இந்த ஆர்டருக்கு தள்ளுபடி, பணம் திரும்பப் பெறுதல் அல்லது இலவச டெலிவரி வழங்க இயலாது. விரும்பினால், டெலிவரியை மாற்றியமைக்கலாம், அதே தொகைக்கு ஆன்லைனில் செலுத்தலாம் அல்லது திருப்பி அனுப்பலாம்.",
    }
    return sanitize_outbound_reply(msgs[_lang(lang)])


def redirect_reply(lang: str) -> str:
    msgs = {
        "en": "I can only help with your pending delivery. Would you like to reschedule a delivery slot, update your address, pay online, or return the order?",
        "hinglish": "Main sirf aapki pending delivery mein madad kar sakta hoon. Kya aap delivery reschedule karna chahte hain, address update karein, online payment karein, ya order return karein?",
        "hi": "मैं केवल आपकी लंबित डिलीवरी में सहायता कर सकता हूँ। क्या आप डिलीवरी पुनर्निर्धारित करना, पता अपडेट करना, ऑनलाइन भुगतान करना, या ऑर्डर वापस करना चाहते हैं?",
        "ta": "உங்கள் நிலுவையிலுள்ள டெலிவரிக்கு மட்டுமே என்னால் உதவ முடியும். டெலிவரியை மாற்றியமைக்க, முகவரியைப் புதுப்பிக்க, ஆன்லைனில் செலுத்த அல்லது திருப்பி அனுப்ப வேண்டுமா?",
    }
    return sanitize_outbound_reply(msgs[_lang(lang)])


def unclear_reply(lang: str) -> str:
    return redirect_reply(lang)


def reminder_message(lang: str, brand: str, awb: str) -> str:
    msgs = {
        "en": f"Friendly reminder: your {brand} order ({awb}) is awaiting your reply to avoid return. Reply with a preferred slot, updated address, prepaid request, or STOP to opt out.",
        "hinglish": f"Reminder: aapka {brand} order ({awb}) return se bachane ke liye aapke reply ka intezaar kar raha hai. Slot, naya address, online payment batayein, ya STOP likhein.",
        "hi": f"अनुस्मारक: आपका {brand} ऑर्डर ({awb}) वापसी से बचाने के लिए आपके उत्तर की प्रतीक्षा में है। स्लॉट, नया पता, ऑनलाइन भुगतान बताएं, या STOP लिखें।",
        "ta": f"நினைவூட்டல்: உங்கள் {brand} ஆர்டர் ({awb}) திரும்பப் பெறுவதைத் தவிர்க்க உங்கள் பதிலுக்காகக் காத்திருக்கிறது. நேரம், முகவரி, ஆன்லைன் கட்டணம் அல்லது STOP என அனுப்பவும்.",
    }
    return sanitize_outbound_reply(msgs[_lang(lang)])


def denied_pending(lang: str) -> str:
    msgs = {
        "en": "No problem, I haven't updated anything yet. How would you like to proceed — reschedule delivery, update your address, pay online, or return the order?",
        "hinglish": "Koi baat nahi, maine abhi kuch update nahi kiya. Aap kaise aage badhna chahte hain — reschedule, address update, online payment, ya return?",
        "hi": "कोई बात नहीं, मैंने अभी कुछ अपडेट नहीं किया है। आप क्या करना चाहते हैं — पुनर्निर्धारण, पता अपडेट, ऑनलाइन भुगतान, या वापसी?",
        "ta": "பரவாயில்லை, இன்னும் எதுவும் புதுப்பிக்கப்படவில்லை. டெலிவரியை மாற்றலாமா, முகவரியைப் புதுப்பிக்கலாமா, ஆன்லைனில் செலுத்தலாமா அல்லது திருப்பி அனுப்பலாமா?",
    }
    return sanitize_outbound_reply(msgs[_lang(lang)])


def writeback_error(lang: str, detail: str = "") -> str:
    msgs = {
        "en": "I couldn't complete the update in our system right now. I've flagged this conversation for our operations team to help you shortly.",
        "hinglish": "Abhi system mein update poora nahi ho saka. Maine yeh chat hamari operations team ko forward kar di hai, ve jaldi aapki madad karenge.",
        "hi": "अभी सिस्टम में अपडेट पूरा नहीं हो सका। मैंने यह चैट हमारी ऑपरेशंस टीम को भेज दी है।",
        "ta": "தற்போது கணினியில் புதுப்பிக்க முடியவில்லை. எங்கள் செயல்பாட்டுக் குழு விரைவில் உதவும் வகையில் இந்த உரையாடலைப் பகிர்ந்துள்ளேன்.",
    }
    return sanitize_outbound_reply(msgs[_lang(lang)])
